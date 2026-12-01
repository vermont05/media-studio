"""Residency: one model in VRAM at a time, loaded on intent or job, unloaded any time, everything timed.

The real load/run work happens in a runner subprocess per runtime (see runtimes/protocol.md); this
file only decides when to ask for it, keeps the model state table, and writes a timings row for
every move between disk, RAM and VRAM. One lock guards the state table and is never held while a
runner is busy. A one-shot job (LTX, swap, 3D) owns the GPU alone through exclusive(): see studio/oneshot.py.
"""
import json
import os
import statistics
import subprocess
import threading
import time
from contextlib import contextmanager

from . import modules, probe
from .errors import UserError

INTENT_DEBOUNCE = 10.0   # one intent per model per window: typing is noisy
INTENT_MAX_AGE = 120.0   # an intent this old is stale: don't load for it when the queue drains
IDLE_POLL = 1.0


class Cancelled(UserError):
    """An op we cancelled on purpose (a job preempted an intent load) — not a box failure."""


class Residency:
    """The box's model residency: runner processes, the state table, intents, and the timings log."""

    def __init__(self, config, db):
        self.config = config
        self.db = db
        self._lock = threading.Lock()
        self._defaults_cache = {}  # model -> WanGP factory settings (static per model)          # guards _models/_intent/_current only
        self._runners = {}                     # runtime -> {proc, lock, next_id}
        self._models = {}                      # model id -> {state, runtime, vram_gb, ram_gb, last_used, vram_mib}
        self._intent = None                    # {"module", "model", "ts"} — latest intent wins
        self._intent_seen = {}                 # model id -> last intent call time (debounce)
        self._current = None                   # {"model", "op", "reason"} of the op in flight on a runner
        self._exclusive = None                 # {"label", "since"} while a one-shot job owns the GPU
        self._idle_stop = threading.Event()
        threading.Thread(target=self._idle_loop, daemon=True, name="studio-idle").start()

    # ---- model table ----

    def _model_info(self, model_id):
        """A model's manifest entry (id, runtime, vram_gb, ram_gb) from any installed module."""
        for manifest in modules.scan(self.config["modules_dir"]):
            for entry in manifest.get("models") or []:
                if entry.get("id") == model_id:
                    return entry
        raise UserError(f"No model '{model_id}' in any module manifest.")

    def _state(self, model_id):
        """This box's row for a model, created from the manifest on first sight."""
        with self._lock:
            row = self._models.get(model_id)
            if row is None:
                entry = self._model_info(model_id)
                vram_gb = entry.get("vram_gb") or 0
                if entry.get("runtime") == "llm":   # the chat model's size is the box's, from studio.toml [llm]
                    vram_gb = (self.config.get("llm") or {}).get("vram_gb") or vram_gb
                row = {"state": "disk", "runtime": str(entry.get("runtime") or ""),
                       "vram_gb": float(vram_gb),
                       "ram_gb": float(entry.get("ram_gb") or 0),
                       "last_used": None, "vram_mib": None}
                self._models[model_id] = row
            return row

    def _vram_model(self):
        """The model id currently in VRAM, or None (one GPU, so at most one)."""
        with self._lock:
            for model_id, row in self._models.items():
                if row["state"] == "vram":
                    return model_id
        return None

    # ---- runner processes ----

    def _runner(self, runtime):
        """This runtime's runner process, started lazily and restarted if it died."""
        runner = self._runners.get(runtime)
        if runner is not None and runner["proc"].poll() is not None:
            runner = None  # dead: start a fresh one below
        if runner is None:
            spec = (self.config["runtimes"] or {}).get(runtime)
            if not spec:
                raise UserError(f"Runtime '{runtime}' isn't installed (engines/<name>/.venv) or listed in studio.toml [runtimes].")
            env = {**os.environ, **(self.config.get("process_env") or {})}   # ROCm settings etc. from env/<gpu>.toml
            if spec.get("repo"):
                env["WANGP_ROOT"] = str(spec["repo"])
            if spec.get("profile"):
                env["WANGP_PROFILE"] = str(spec["profile"])
            env.update({str(k): str(v) for k, v in (spec.get("env") or {}).items()})   # e.g. the llm runner's server
            proc = subprocess.Popen([spec["python"], spec["runner"]], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True, bufsize=1, env=env)
            runner = {"proc": proc, "lock": threading.Lock(), "next_id": 0}
            self._runners[runtime] = runner
        return runner

    def _request(self, runtime, op, on_progress=None, **fields):
        """Send one request to a runner and wait for its done event, forwarding progress; the op lock serializes the runner."""
        runner = self._runner(runtime)
        with runner["lock"]:
            runner["next_id"] += 1
            rid = runner["next_id"]
            runner["proc"].stdin.write(json.dumps({"id": rid, "op": op, **fields}) + "\n")
            runner["proc"].stdin.flush()
            while True:
                line = runner["proc"].stdout.readline()
                if line == "":
                    raise UserError(f"The '{runtime}' runner stopped answering.")
                line = line.strip()
                if not line.startswith("{"):
                    continue  # log text
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("id") != rid:
                    continue
                kind = event.get("event")
                if kind == "progress":
                    if on_progress:
                        on_progress(str(event.get("stage") or ""), float(event.get("fraction") or 0.0))
                elif kind == "done":
                    return event
                elif kind == "error":
                    message = str(event.get("message") or "")
                    if "cancel" in message.lower():
                        raise Cancelled(f"The '{runtime}' runner cancelled the {op}.")
                    raise UserError(f"'{runtime}' runner: {message}")

    def cancel_current(self):
        """A user cancel: tell the busy runner (if any) to stop its op as soon as it can."""
        self._cancel_current()

    def _cancel_current(self):
        """Tell a busy runner to stop its op as soon as it can (a job preempts an intent load)."""
        with self._lock:
            current = self._current
        if current is None:
            return
        runner = self._runners.get(current["runtime"])
        try:
            runner["proc"].stdin.write(json.dumps({"id": 0, "op": "cancel"}) + "\n")
            runner["proc"].stdin.flush()
        except (OSError, ValueError, KeyError, TypeError):
            pass  # a runner that can't hear is handled when its op's reader hits EOF

    # ---- transitions ----

    def _timing(self, model, from_state, to_state, seconds, event):
        """One timings row per move: that table is the whole point of this file."""
        self.db.insert_timing(box=self.config["name"], model=model,
                              runtime=self._state(model)["runtime"],
                              from_state=from_state, to_state=to_state, seconds=round(seconds, 3),
                              vram_mib=int(event.get("vram_mib") or 0),
                              ram_mib=int(event.get("ram_mib") or 0), ts=time.time())

    def _load(self, model, reason, on_progress=None):
        """Send the load, record the from_state we came from (ram and disk are different costs), flip to vram."""
        row = self._state(model)
        from_state = row["state"] if row["state"] in ("ram", "disk") else "disk"
        done = threading.Event()
        with self._lock:
            row["state"] = "loading"
            listeners = [on_progress] if on_progress else []
            self._current = {"model": model, "op": "load", "reason": reason,
                             "runtime": row["runtime"], "done": done, "listeners": listeners}
        started = time.time()

        def fan_out(stage, fraction):  # a job that arrives mid-load (an intent load) joins its progress
            for listener in list(listeners):
                try:
                    listener(stage, fraction)
                except Exception:
                    pass
        try:
            event = self._request(row["runtime"], "load", on_progress=fan_out, model=model)
        except Cancelled:
            with self._lock:
                row["state"] = "disk"
                self._current = None
            done.set()
            raise
        except UserError:
            with self._lock:
                row["state"] = "disk"
                self._current = None
            done.set()
            raise
        seconds = time.time() - started
        with self._lock:
            row["state"] = "vram"
            row["last_used"] = time.time()
            row["vram_mib"] = int(event.get("vram_mib") or 0)
            self._current = None
        done.set()  # without this a job waiting on an intent load of its model waited forever
        self._timing(model, from_state, "vram", seconds, event)

    def _unload(self, model):
        """Drop a VRAM model to RAM (the runner keeps it warm if it can) and time it."""
        row = self._state(model)
        done = threading.Event()
        with self._lock:
            row["state"] = "unloading"
            self._current = {"model": model, "op": "unload", "reason": "auto",
                             "runtime": row["runtime"], "done": done}
        started = time.time()
        try:
            event = self._request(row["runtime"], "unload")
        except Cancelled:
            with self._lock:
                row["state"] = "vram"
                self._current = None
            done.set()
            raise
        except UserError:
            with self._lock:
                row["state"] = "vram"
                self._current = None
            done.set()
            raise
        with self._lock:
            row["state"] = "ram"
            self._current = None
        self._timing(model, "vram", "ram", time.time() - started, event)

    def unload(self, model):
        """Manual unload (the Models panel button): VRAM -> RAM; anything else is already unloaded."""
        row = self._state(model)
        if row["state"] == "vram":
            self._unload(model)
        return self._state(model)["state"]

    def evict(self, model):
        """Manual evict: free RAM as well, so the model is back on disk."""
        row = self._state(model)
        if row["state"] == "vram":
            self.unload(model)
            row = self._state(model)
        if row["state"] != "ram":
            return row["state"]
        with self._lock:
            row["state"] = "unloading"
        started = time.time()
        event = self._request(row["runtime"], "evict")
        with self._lock:
            row["state"] = "disk"
            row["vram_mib"] = None
        self._timing(model, "ram", "disk", time.time() - started, event)
        return "disk"

    @contextmanager
    def exclusive(self, label):
        """The GPU belongs to one one-shot process (LTX, a swap worker): free every resident model first,
        say so on /api/models, and refuse intent loads until the command is done."""
        self._drop_intent(None)
        with self._lock:
            residents = [model for model, row in self._models.items() if row["state"] == "vram"]
            self._exclusive = {"label": str(label), "since": time.time()}
        for model in residents:  # timed as usual: a one-shot job pays for what it cleared
            try:
                self._unload(model)
            except UserError:
                pass  # a runner that won't answer must not stop the job; its VRAM is checked by the job itself
        if self.config.get("exclusive_stops_runners"):
            self._stop_runners()
        try:
            yield self._exclusive
        finally:
            with self._lock:
                self._exclusive = None

    def _stop_runners(self):
        """8 GB cards (env exclusive_stops_runners): a runner keeps its GPU context (~0.6 GB on em680) even with
        every model moved to RAM, and a one-shot job (Pixal3D's NAF step) needs that too. Stop the runner processes;
        their models are back on disk and the next job starts a fresh runner."""
        for runtime, runner in list(self._runners.items()):
            proc = runner["proc"]
            with runner["lock"]:
                if proc.poll() is None:
                    try:
                        proc.stdin.write(json.dumps({"id": -1, "op": "quit"}) + "\n")
                        proc.stdin.flush()
                        proc.wait(timeout=15)
                    except Exception:
                        proc.terminate()
                        try:
                            proc.wait(timeout=10)
                        except Exception:
                            proc.kill()
                self._runners.pop(runtime, None)
            with self._lock:
                for row in self._models.values():
                    if row["runtime"] == runtime and row["state"] in ("ram", "vram"):
                        row["state"] = "disk"

    def busy_with(self):
        """{"label", "since"} while a one-shot job owns the GPU, else None (intent loads are refused then)."""
        with self._lock:
            return self._exclusive

    def defaults(self, model, on_progress=None):
        """The runtime's factory settings for a model ({} from the fake runner); the base a module builds on.
        Cached: they never change. If a load is in flight on this runtime (an intent load), the request waits
        behind it, so the caller joins that load's progress instead of sitting silently at "todo"."""
        cached = self._defaults_cache.get(model)
        if cached is not None:
            return dict(cached)
        row = self._state(model)
        with self._lock:
            current = self._current
            if (on_progress and current and current.get("op") == "load"
                    and current.get("runtime") == row["runtime"]):
                current.setdefault("listeners", []).append(
                    lambda stage, fraction: on_progress(f"loading: {stage}", fraction))
        if on_progress and current and current.get("op") == "load":
            on_progress("loading: joining the load started when you typed", 0.0)
        try:
            event = self._request(row["runtime"], "defaults", model=model)
        except UserError:
            return {}  # a runtime that has no factory settings is the module's problem, not a box failure
        settings = dict(event.get("settings") or {})
        self._defaults_cache[model] = settings
        return dict(settings)

    def ensure(self, model, reason="job", on_progress=None):
        """Make sure model is the one in VRAM: unload the current one first. Blocks for jobs, threaded for intent."""
        row = self._state(model)
        if reason == "intent" and self.busy_with() is not None:
            return  # a one-shot job owns the GPU: the recorded intent is all an intent can do
        if reason == "job":
            self._drop_intent(model)
        while True:
            with self._lock:
                state = row["state"]
                current = self._current
                vram_model = next((m for m, r in self._models.items() if r["state"] == "vram"), None)
            if state == "vram" and current is None:
                row["last_used"] = time.time()
                return
            if current is not None:
                if current["model"] == model:
                    if reason == "job":
                        if on_progress and current.get("op") == "load" and on_progress not in current.get("listeners", []):
                            current.setdefault("listeners", []).append(on_progress)
                            on_progress("joining the load started when you typed", 0.0)
                        current["done"].wait()
                        continue
                    return  # intent: something for this model is already in flight
                if reason == "job":
                    self._cancel_current()  # a job wins over an intent load of another model
                    current["done"].wait()
                    continue
                return  # intent: a job owns the runner right now; the intent record is enough
            break
        if vram_model and vram_model != model:
            self._unload(vram_model)
        self._load(model, reason, on_progress)

    # ---- intent ----

    def _drop_intent(self, model):
        """A job is newer than any intent: a recorded intent for another model is forgotten, so the queue
        emptying doesn't hand the GPU back to it (opening Chat, then generating an image, must not reload chat)."""
        with self._lock:
            if self._intent is not None and self._intent.get("model") != model:
                self._intent = None

    def managed(self, model_id):
        """True when this box can load/unload the model (its runtime is configured); the chat model is only
        managed where studio.toml [llm] has vram_gb."""
        try:
            return self._state(model_id)["runtime"] in (self.config.get("runtimes") or {})
        except UserError:
            return False

    def intent(self, module_id, model_id):
        """Record intent for a model; start a background load only when the GPU is free and the box can fit it."""
        from . import jobs  # local: jobs wires ctx.residency, a top-level import would be circular
        if not self.managed(model_id):
            return "unmanaged"
        row = self._state(model_id)
        now = time.time()
        with self._lock:
            recent = self._intent_seen.get(model_id)
            self._intent_seen[model_id] = now
            self._intent = {"module": module_id, "model": model_id, "ts": now}  # latest wins
            debounced = recent is not None and now - recent < INTENT_DEBOUNCE
            state = row["state"]
        if debounced or state in ("vram", "loading", "unloading"):
            return state
        with self._lock:
            if self._exclusive is not None:
                return state  # a one-shot job owns the GPU: record only, queue_drained picks it up after
        free = probe.free_vram_mib()
        with self._lock:  # our own resident model gets unloaded first, so its VRAM counts as free
            resident = next((r for m, r in self._models.items() if r["state"] == "vram" and m != model_id), None)
        if free is not None and resident is not None:
            free += int(resident.get("vram_gb", 0) * 1024)
        if free is not None and row["vram_gb"] * 1024 > free:
            return state  # can't fit the model on this GPU: record only
        if jobs.busy():
            return state  # never load on intent while a job runs; queue_drained picks this up later
        threading.Thread(target=self._intent_load, args=(model_id,), daemon=True,
                         name=f"studio-intent-{model_id}").start()
        return "loading"

    def _intent_load(self, model_id):
        try:
            self.ensure(model_id, "intent")
        except UserError:
            pass  # a lost race with a job is normal: the job's ensure will load its own model

    def queue_drained(self):
        """Called by the worker after the queue empties: a fresh recorded intent gets its load started."""
        from . import jobs
        with self._lock:
            intent = self._intent
        if intent is None or time.time() - intent["ts"] > INTENT_MAX_AGE:
            return
        if jobs.busy():
            return
        row = self._state(intent["model"])
        with self._lock:
            if row["state"] in ("vram", "loading", "unloading"):
                return
        threading.Thread(target=self._intent_load, args=(intent["model"],), daemon=True,
                         name=f"studio-intent-{intent['model']}").start()

    # ---- the idle timer ----

    def _idle_loop(self):
        """Unload a VRAM model that sat idle past idle_unload_seconds (0 turns this off)."""
        while not self._idle_stop.wait(IDLE_POLL):
            limit = float(self.config.get("idle_unload_seconds") or 0)
            if limit <= 0:
                continue
            now = time.time()
            with self._lock:
                idle = [m for m, r in self._models.items()
                        if r["state"] == "vram" and r["last_used"] and now - r["last_used"] >= limit]
            for model in idle:
                try:
                    self._unload(model)
                except UserError:
                    pass

    # ---- running jobs ----

    def run(self, model, settings, out_dir, on_progress=None):
        """The job path: make sure the model is loaded, then run it on its runner, forwarding progress.
        A model already in VRAM answers "warm" — the job's load step is skipped, not timed."""
        warm = self._state(model)["state"] == "vram"
        self.ensure(model, "job", lambda stage, fraction: on_progress and on_progress(f"loading: {stage}", fraction))
        if warm and on_progress is not None:
            on_progress("warm", 1.0)
        row = self._state(model)
        done = threading.Event()
        with self._lock:
            self._current = {"model": model, "op": "run", "reason": "job",
                             "runtime": row["runtime"], "done": done}
        try:
            event = self._request(row["runtime"], "run", on_progress=on_progress, model=model,
                                  settings=settings, out_dir=str(out_dir))
        finally:
            with self._lock:
                self._current = None
            row["last_used"] = time.time()
            done.set()
        return list(event.get("files") or [])

    # ---- reporting ----

    def stats(self):
        """Per model: its state, runtime, last_used, latest vram_mib, and count/median/p90 per transition."""
        with self._lock:
            models = {model: dict(row) for model, row in self._models.items()}
        out = {}
        for model, row in models.items():
            transitions = {}
            out[model] = {"state": row["state"], "runtime": row["runtime"],
                          "last_used": row["last_used"], "vram_mib": row["vram_mib"],
                          "transitions": transitions}
        for row in self.db.list_timings():
            key = f"{row['from_state']}->{row['to_state']}"
            entry = out.setdefault(row["model"], {"state": "disk", "runtime": row["runtime"],
                                                  "last_used": None, "vram_mib": None,
                                                  "transitions": {}})
            seconds = entry["transitions"].setdefault(key, [])
            seconds.append(float(row["seconds"] or 0))
        for entry in out.values():
            for key, seconds in entry["transitions"].items():
                seconds.sort()
                n = len(seconds)
                entry["transitions"][key] = {"count": n,
                                             "median_seconds": statistics.median(seconds),
                                             "p90_seconds": seconds[min(n - 1, int(0.9 * n))]}
        return {"models": out, "exclusive": self.busy_with()}


_instance = None


def init(config, db):
    """Create the box's Residency (called once from server.prepare)."""
    global _instance
    _instance = Residency(config, db)
    return _instance


def get():
    """The Residency instance modules use through ctx, or None before the server prepared."""
    return _instance
