#!/usr/bin/env python3 -I
"""Wan2GP runner: the studio runner protocol (runtimes/protocol.md) on top of WanGP's in-process API.

Started by the studio with the Wan2GP venv python. The model id in a request IS the WanGP model_type
(the module manifests use those names), so no name table lives here.

stdout carries protocol lines only. WanGP's own console output is routed to stderr:
  * init() runs with console_output=False, so its banner is skipped, and every print during import is
    redirected to stderr;
  * during a run, WanGP's stdout/stderr are captured by the API and only re-emitted as progress/log
    events (console_output=False keeps them off the real console);
  * load/defaults print straight from our worker thread, so those are wrapped in redirect_stdout(stderr).

What this runner can and cannot promise:
  * load really loads: it calls wgp.load_models() the same way generate_media() does and sets the same
    globals (wan_model, offloadobj, reload_needed), so a job after a warm load pays no load cost.
  * unload/evict both call wgp.release_model(), which frees VRAM *and* RAM: WanGP has no "kept in RAM"
    state, so after either one the model is back on disk. Reported honestly as state "disk".
"""
import contextlib
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

_PROTO = sys.__stdout__  # the server reads protocol lines here, whatever sys.stdout is redirected to later
_PROTO_LOCK = threading.Lock()  # load/run threads and the main loop all emit
ENGINE = Path(__file__).resolve().parents[1]  # engines/wangp/


# ---------------------------------------------------------------- configuration

def _wangp_settings():
    """Where WanGP lives and which memory profile to ask for. The studio passes both when it starts the runner
    (WANGP_ROOT from the engine's upstream checkout, WANGP_PROFILE from env/<gpu>.toml)."""
    root = os.environ.get("WANGP_ROOT") or str(ENGINE / "upstream")
    profile = os.environ.get("WANGP_PROFILE") or 4
    return str(root), str(profile)


def log(line):
    """A log line for the humans: stderr, never stdout (the server reads stdout as JSON)."""
    sys.stderr.write(f"[wangp_runner] {line}\n")
    sys.stderr.flush()


# ---------------------------------------------------------------- the runner

class Runner:
    """One WanGP session, one op at a time, cancel answered from the main loop while an op runs."""

    def __init__(self):
        self.root, self.profile = _wangp_settings()
        self.session = None
        self._job = None                 # the SessionJob of the run in flight (cancel goes to it)
        self._cancel = threading.Event()  # checked by the load's abort predicate and by the run loop
        self._model = None               # the model this runner believes is in VRAM
        self._busy = False

    # ---- protocol ----

    def emit(self, rid, event, **fields):
        """A protocol line on the real stdout. sys.stdout can't be used: load redirects it to stderr and WanGP
        captures it during a run, which silently swallowed every progress event."""
        line = json.dumps({"id": rid, "event": event, **fields}) + "\n"
        with _PROTO_LOCK:
            _PROTO.write(line)
            _PROTO.flush()

    def progress(self, rid, stage, fraction=0.0):
        self.emit(rid, "progress", stage=str(stage), fraction=float(fraction or 0.0))

    # ---- memory numbers ----

    def memory(self):
        """(vram_mib, ram_mib): torch's reserved VRAM and this process's RSS, 0 when unavailable."""
        vram = 0
        try:
            import torch
            if torch.cuda.is_available():
                vram = int(torch.cuda.memory_reserved() // (1024 * 1024))
        except Exception:
            vram = 0
        ram = 0
        try:
            for line in Path("/proc/self/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    ram = int(line.split()[1]) // 1024  # kB -> MiB
                    break
        except Exception:
            ram = 0
        return vram, ram

    def _memory_event(self, rid, **extra):
        vram, ram = self.memory()
        self.emit(rid, "done", vram_mib=vram, ram_mib=ram, **extra)

    # ---- the session, lazily ----

    def _runtime(self, rid):
        """The WanGP session, initialized on the first op that needs it (the init time is one progress event)."""
        if self.session is not None:
            return self.session, self.session._ensure_runtime().module
        sys.path.insert(0, str(self.root))
        os.chdir(self.root)
        from shared.api import init

        started = time.time()
        self.progress(rid, "init", 0.0)
        with contextlib.redirect_stdout(sys.stderr):
            self.session = init(root=self.root,
                                cli_args=["--attention", "sdpa", "--profile", self.profile],
                                console_output=False, console_isatty=False)
        log(f"init took {time.time() - started:.1f}s (root={self.root}, profile={self.profile})")
        self.progress(rid, "init", 1.0)
        return self.session, self.session._ensure_runtime().module

    # ---- ops ----

    def defaults(self, request):
        """The model's full WanGP factory settings, so a module builds on the real defaults."""
        rid = request.get("id")
        session, _ = self._runtime(rid)
        with contextlib.redirect_stdout(sys.stderr):
            settings = session.get_default_settings(str(request.get("model") or ""))
        self.emit(rid, "done", settings=settings)

    def load(self, request):
        """Load without generating: load_models() exactly as generation calls it, plus its globals."""
        rid, model = request.get("id"), str(request.get("model") or "")
        session, wgp = self._runtime(rid)
        self._cancel.clear()
        from shared.api import _GENERATION_LOCK, _pushd

        with _GENERATION_LOCK, _pushd(self.root), contextlib.redirect_stdout(sys.stderr):
            session._prepare_state_for_run([])
            gen = session._state["gen"]
            gen["abort"] = False
            try:
                image_mode = int(session.get_default_settings(model).get("image_mode") or 0)
                model_def = wgp.get_model_def(model)
                if model_def is None:
                    raise ValueError(f"Unknown WanGP model_type '{model}'.")
                groups = wgp.get_model_config_groups(model, model_def)
                config = wgp.model_config_groups.normalize_config_selection(groups, "")
                output_type = wgp.get_profile_type_for_model(model, image_mode)

                def loading_progress(phase, completed, total, model_id):
                    fraction = (completed / total) if total else 0.0
                    self.progress(rid, phase, fraction)

                callback = wgp.offload.LoadingCallback(
                    lambda: self._cancel.is_set() or bool(gen.get("abort", False)), loading_progress)
                wan_model, offloadobj = wgp.load_models(
                    model, -1, output_type=output_type, config_id=config, gen=gen,
                    loading_callback=callback, overrides={})
                wgp.wan_model, wgp.offloadobj = wan_model, offloadobj
                wgp.reload_needed = False
            except wgp.offload.LoadingCancelled:
                wgp.release_model()
                self._model = None
                self.emit(rid, "error", message="cancelled")
                return
            except Exception as error:
                log(traceback.format_exc())
                with contextlib.suppress(Exception):
                    wgp.release_model()
                self._model = None
                self.emit(rid, "error", message=f"{type(error).__name__}: {error}")
                return
            finally:
                session._reset_state_after_run()
        self._model = model
        self._memory_event(rid)

    def _release(self, request, reason):
        """unload and evict are the same move in WanGP: release_model() frees VRAM and RAM alike."""
        rid = request.get("id")
        if self.session is None:
            self._memory_event(rid, state="disk")  # nothing was ever loaded here
            return
        wgp = self.session._ensure_runtime().module
        with contextlib.redirect_stdout(sys.stderr):
            wgp.release_model()
        self._model = None
        log(f"released ({reason})")
        self._memory_event(rid, state="disk")

    def unload(self, request):
        self._release(request, "unload")

    def evict(self, request):
        self._release(request, "evict")

    def run(self, request):
        """One WanGP task: merge over the factory defaults, submit_task, stream events, answer with the files."""
        rid = request.get("id")
        settings = request.get("settings")
        out_dir = str(request.get("out_dir") or ".")
        if not isinstance(settings, dict):
            self.emit(rid, "error", message="run needs a settings dict.")
            return
        session, _ = self._runtime(rid)
        self._cancel.clear()
        try:
            with contextlib.redirect_stdout(sys.stderr):
                merged = session.merge_settings_with_defaults(settings)
            session._output_dir = Path(out_dir)  # _configure_runtime points every save path at it
            job = session.submit_task(merged)
            self._job = job
            failure = None
            fraction = 0.0
            for event in job.events.iter(timeout=0.5):
                if self._cancel.is_set():
                    job.cancel()
                data = event.data
                if event.kind == "progress":
                    if data.total_steps:
                        fraction = max(0.0, min(1.0, data.current_step / data.total_steps))
                    elif data.progress is not None:
                        fraction = max(0.0, min(1.0, data.progress / 100.0))
                    self.progress(rid, data.phase or data.status or "working", fraction)
                elif event.kind == "status":
                    self.progress(rid, str(data or "working"), fraction)
                elif event.kind in ("info", "stdout", "stderr"):
                    log(str(data).rstrip())
                elif event.kind == "error" and failure is None:
                    failure = str(getattr(data, "message", data) or "generation failed")
                elif event.kind in ("started", "preview", "output", "refresh_models"):
                    pass
            result = job.result()
        except Exception as error:
            log(traceback.format_exc())
            self.emit(rid, "error", message=f"{type(error).__name__}: {error}")
            return
        finally:
            self._job = None
        if job.cancel_requested or self._cancel.is_set():
            self.emit(rid, "error", message="cancelled")
            return
        files = [str(path) for path in (result.generated_files or [])]
        if not result.success:
            message = failure or str(result.errors[0] if result.errors else "generation failed")
            self.emit(rid, "error", message=str(message))
            return
        if not files:
            self.emit(rid, "error", message="WanGP finished without producing a file.")
            return
        self._model = str(merged.get("model_type") or self._model or "")
        self.emit(rid, "done", files=files)

    def status(self, request):
        """The truth about this runner: a model is either in VRAM here or on disk (WanGP keeps no RAM copy)."""
        resident = None
        if self.session is not None:
            wgp = self.session._ensure_runtime().module
            if getattr(wgp, "wan_model", None) is not None:
                resident = str(getattr(wgp, "transformer_type", "") or self._model or "")
        self.emit(request.get("id"), "done", model=resident, state="vram" if resident else "disk")

    # ---- the loop ----

    def _guarded(self, op, request):
        """An op that throws must still answer with an error: the runner keeps serving after it."""
        try:
            getattr(self, op)(request)
        except Exception as error:  # a broken WanGP op must never kill the process
            log(traceback.format_exc())
            self.emit(request.get("id"), "error", message=f"{type(error).__name__}: {error}")
        self._busy = False

    def serve(self):
        """JSON lines in, events out. load/run run on a worker thread so cancel() can be answered mid-op."""
        while True:
            line = sys.stdin.readline()
            if not line:
                return
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                request = json.loads(line)
            except ValueError:
                continue
            op = request.get("op")
            if op == "quit":
                return
            if op == "cancel":
                self._cancel.set()
                if self._job is not None:
                    self._job.cancel()
                continue
            if op not in ("load", "unload", "evict", "run", "status", "defaults"):
                self.emit(request.get("id"), "error", message=f"unknown op {op!r}")
                continue
            self._busy = True
            if op in ("load", "run"):  # slow: keep reading stdin so a cancel can arrive
                threading.Thread(target=self._guarded, args=(op, request), daemon=True,
                                 name=f"wangp-{op}").start()
            else:
                self._guarded(op, request)


def main():
    Runner().serve()


if __name__ == "__main__":
    main()
