"""The job queue: one worker thread, so a box never runs two jobs (or two GPU loads) at once.

create() validates the request and queues; run() is the module's own code, run on the worker thread.
Progress writes are throttled to one per 2 s (plus every stage change) so a chatty job doesn't hammer sqlite.
Each job carries a step list from its manifest ("steps" in module.json); ctx.step() walks it, and the
step start/finish times are what the ETA and the UI's step list read.
"""
import json
import os
import queue
import re
import shutil
import statistics
import threading
import time
from pathlib import Path

from . import db, ingredients, modules, oneshot, probe, residency as residency_mod, scenes as scenes_mod
from . import posters as posters_mod
from . import thumbs as thumbs_mod
from .errors import UserError

MAX_SLUG = 40
THROTTLE = 2.0
LOG_MAX = 64 * 1024
LOAD_STEP = "Load model"
_queue = queue.Queue()
_worker = None
_progress_state = {}  # job id -> (last write time, last stage written)
_step_state = {}      # job id -> {"steps": [step dicts], "current": int} — the worker thread's live step list
_cancelled = set()    # jobs the user asked to stop; their runner/worker gets the word
_active = {"job": None}  # the job id the worker is running right now (residency asks: may I load on intent?)
_residency = None  # set by start(): queue-drained intents and ctx.residency live here
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
CORE_MODULES = {"scenes"}  # core features that queue jobs without a modules/ folder


class ReviewPaused(Exception):
    """Raised by a module's run() to park its job for the user: the worker moves on, the job waits."""

    def __init__(self, review=None):
        super().__init__((review or {}).get("title", "Review"))
        self.review = review or {}


_issued_ids = set()          # ids handed out by this process, so two threads in the same second never share one
_issued_lock = threading.Lock()


def new_id(text, suffix=""):
    """A folder/job name for a new job: time + a slug of the text, e.g. 20261110-221500-dog-jumping.
    suffix is what the caller appends to make an asset/scene id (-u uploads, -t text, -s scenes, -f frames, -v voices):
    the result is free both as a job id and, with the suffix, as an asset id, and is never handed out twice."""
    base = f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', (text or '').lower()).strip('-')[:MAX_SLUG]}".strip("-")
    # two submits in the same second with the same text: add -b, -c, ... (not -2: asset ids are <job id>-<n>)
    candidate, extra = base, 1
    with _issued_lock:
        while (candidate in _issued_ids or db.get_job(candidate) is not None
               or db.get_asset(f"{candidate}{suffix}") is not None):
            candidate = f"{base}-{chr(ord('a') + extra)}" if extra < 26 else f"{base}-x{extra}"
            extra += 1
        _issued_ids.add(candidate)
    return candidate


def _job_dir(config, job_id):
    path = Path(config["jobs_dir"]) / job_id
    path.mkdir(parents=True, exist_ok=True)
    return path


MENTION_FIELDS = ("prompt", "text", "idea")  # the modules' main prompt fields, where @mentions mean something


def _apply_mentions(body):
    """Resolve the @ingredients in the request's main text field: the prompt keeps the plain names,
    and the mentioned asset ids travel to the module in body["ingredients"] (lineage is added in create())."""
    for key in MENTION_FIELDS:
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            cleaned, mentioned = ingredients.resolve(value)
            if not mentioned:
                return body, []
            body = {**body, key: cleaned, "ingredients": mentioned}
            return body, mentioned
    return body, []


def _make_callbacks(config, job_id):
    """log() appends to the job's log file; progress() writes stage/progress at most every THROTTLE seconds;
    step(name, detail, fraction) walks the job's declared steps: the previous running step is marked done,
    earlier todo steps are marked skipped (the job moved past them), this one becomes running."""
    log_path = _job_dir(config, job_id) / "job.log"

    def log(line):
        with open(log_path, "a") as target:
            target.write(f"{time.strftime('%H:%M:%S')} {line}\n")

    def snapshot():
        """This job's live step list (worker thread only; seeded from the row on first use)."""
        entry = _step_state.get(job_id)
        if entry is None:
            job = db.get_job(job_id)
            if job is None:
                return None
            steps = [dict(item) for item in (job.get("steps") or [])]
            current = next((i for i, item in enumerate(steps) if item.get("state") == "running"), -1)
            entry = {"steps": steps, "current": current}
            _step_state[job_id] = entry
        return entry

    def step(name, detail=None, fraction=None):
        entry = snapshot()
        name, steps = str(name).strip(), (entry or {}).get("steps")
        if not name or steps is None:
            return
        index = next((i for i, item in enumerate(steps) if item.get("name") == name), None)
        if index is None:  # a module stepped beyond its manifest: the log shows it, the list follows
            steps.append({"name": name, "state": "todo", "started": None, "finished": None,
                          "detail": None, "fraction": None})
            index = len(steps) - 1
        now = time.time()
        value = max(0.0, min(1.0, float(fraction))) if fraction is not None else None
        current = entry["current"]
        if current == index:  # the running step reports again: update detail/fraction in place
            item = steps[index]
            changed = False
            if detail is not None and item.get("detail") != str(detail):
                item["detail"] = str(detail)
                changed = True
            if value is not None and item.get("fraction") != value:
                item["fraction"] = value
                changed = True
            if changed:
                db.update_job(job_id, steps=steps)
            return
        if 0 <= current < len(steps) and steps[current].get("state") == "running":
            steps[current]["state"] = "done"
            steps[current]["finished"] = now
        for item in steps[:index]:
            if item.get("state") == "todo":
                item["state"] = "skipped"
                item["finished"] = now
        item = steps[index]
        item["state"] = "running"
        if item.get("started") is None:
            item["started"] = now
        if detail is not None:
            item["detail"] = str(detail)
        if value is not None:
            item["fraction"] = value
        entry["current"] = index
        db.update_job(job_id, steps=steps)

    def progress(stage, fraction):
        stage = str(stage)
        fraction = max(0.0, min(1.0, float(fraction)))
        if stage == "warm":  # residency says the model was already in VRAM: its step is skipped
            entry = snapshot()
            if entry is not None:
                for i, item in enumerate(entry["steps"]):
                    if item.get("name") == LOAD_STEP and item.get("state") == "todo" and i != entry["current"]:
                        item["state"] = "skipped"
                        item["finished"] = time.time()
                        db.update_job(job_id, steps=entry["steps"])
            return
        if stage.startswith("loading:"):  # the residency load is this job's "Load model" step
            step(LOAD_STEP, detail=stage[len("loading:"):].strip(), fraction=fraction)
        now = time.time()
        last = _progress_state.get(job_id)
        throttled = last is not None and last[1] == stage and now - last[0] < THROTTLE
        _progress_state[job_id] = (now, stage)
        entry = _step_state.get(job_id)
        steps = None
        if entry is not None:
            steps = entry["steps"]
            index = entry["current"]
            if 0 <= index < len(steps) and steps[index].get("state") == "running":
                steps[index]["fraction"] = fraction  # the running step owns the job's fraction
                if not steps[index].get("detail"):
                    steps[index]["detail"] = stage
        if throttled:
            return
        if steps is None:
            db.update_job(job_id, stage=stage, progress=fraction)
        else:
            db.update_job(job_id, stage=stage, progress=fraction, steps=steps)

    return log, progress, step


def busy():
    """True while a job is running or queued: the residency manager must not load a model on intent then."""
    return _active["job"] is not None or not _queue.empty()


def busy():
    """True while a job runs or waits: the residency manager never loads a model on intent then."""
    return _active["job"] is not None or not _queue.empty()


ACTIVE = ("queued", "running", "waiting", "reviewed")


def find_active_twin(module_id, action, params, reuse_done=False):
    """The queued/running/waiting job with exactly these params (same module + action), or None. With reuse_done (a
    module's REUSE_DONE lists the action: its result can't change for the same params, e.g. importing a rig), a finished
    job whose outputs are all still in the library counts too."""
    wanted = json.loads(json.dumps(params, default=str))   # the form the row stores (tuples -> lists, ...)
    for job in db.list_jobs(module=module_id, limit=200):
        if job["action"] != action or job.get("params") != wanted:
            continue
        if job["status"] in ACTIVE:
            return job
        if reuse_done and job["status"] == "done" and job.get("outputs") and all(db.get_asset(a) for a in job["outputs"]):
            return job
    return None


def create(config, body):
    """Validate a job request, build params via the module's create(), and queue it. Returns the job."""
    module_id = str(body.get("module", ""))
    action = str(body.get("action", ""))
    core = module_id in CORE_MODULES
    manifest = modules.manifest_for(module_id, config)
    if manifest is None:
        raise UserError(f"Module '{module_id}' isn't installed on this box.")
    if not core:
        ok, reason = modules.runnable(manifest, probe.probe(config["data_dir"]), config)
        if not ok:
            raise UserError(f"Module '{module_id}' can't run here: {reason}")
    known = [item for item in manifest.get("actions", []) if item.get("id") == action]
    if not known:
        raise UserError(f"Module '{module_id}' has no action '{action}'.")
    body = dict(body)
    allow_duplicate = bool(body.pop("allow_duplicate", False))
    inputs = body.get("inputs") or []
    if not isinstance(inputs, list) or any(not isinstance(item, str) or not SAFE_ID.match(item) or db.get_asset(item) is None for item in inputs):
        raise UserError("Every input must be an asset that's in the library.")
    body, mentioned = _apply_mentions(body)
    api = modules.load_api(manifest)
    job_id = new_id(f"{action} {body.get('prompt', '')} {body.get('text', '')}")
    log, progress, step = _make_callbacks(config, job_id)
    step_names = ((manifest.get("steps") or {}).get(action)) or []
    initial_steps = [{"name": str(name), "state": "todo", "started": None, "finished": None,
                      "detail": None, "fraction": None} for name in step_names]
    if core:  # core features (scenes export) build their params right here; no module create(), no residency
        params = {"action": action, "inputs": inputs, "prompt": str(body.get("prompt") or "")}
        for key in ("scene", "clips"):
            if key in body:
                params[key] = body[key]
    else:
        ctx = modules.make_ctx(config, {"id": job_id, "module": module_id, "action": action},
                               _job_dir(config, job_id), log, progress, step)
        ctx.residency = residency_mod.get()
        params = api.create(action, body, ctx)
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise UserError(f"Module '{module_id}' create() must return a dict.")
        if hasattr(api, "steps_for"):   # the steps this job's route really runs, instead of the manifest's full list
            names = api.steps_for(action, params)
            if names:
                initial_steps = [{"name": str(name), "state": "todo", "started": None, "finished": None,
                                  "detail": None, "fraction": None} for name in names]
    if mentioned:  # @mentions are inputs too: lineage records the ingredients, modules see params["ingredients"]
        params["inputs"] = list(dict.fromkeys([*(params.get("inputs") or []), *mentioned]))
        params["ingredients"] = mentioned
    params.setdefault("inputs", inputs)
    if not allow_duplicate:
        twin = find_active_twin(module_id, action, params,
                                reuse_done=not core and action in getattr(api, "REUSE_DONE", ()))
        if twin is not None:   # a double click or a resubmit: hand back the job already in the queue
            return dict(twin, duplicate=True)
    _step_state.pop(job_id, None)  # seed from the row (initial steps from the manifest)
    job = db.insert_job({"id": job_id, "module": module_id, "action": action, "status": "queued",
                         "stage": None, "progress": 0.0, "params": params, "outputs": [],
                         "error": None, "created": time.time(), "started": None, "finished": None,
                         "meta": {}, "steps": initial_steps})
    _queue.put(job_id)
    return job


def register_outputs(config, job, outputs, first_index=0):
    """Move each output file into data/assets/<asset id><suffix> and add the asset row with its parents.
    first_index keeps a review job's continuation from reusing the asset ids its first pass already registered."""
    assets_dir = Path(config["assets_dir"])
    assets_dir.mkdir(parents=True, exist_ok=True)
    parents = job.get("params", {}).get("inputs") or []
    created = []
    for index, item in enumerate(outputs):
        source = Path(str(item.get("path", "")))
        if not source.is_file():
            raise UserError(f"The module's output {index} has no file at {source}.")
        asset_id = f"{job['id']}-{first_index + index}"
        while db.get_asset(asset_id) is not None:  # a paused job's first pass may have used this id already
            first_index += 1
            asset_id = f"{job['id']}-{first_index + index}"
        if not SAFE_ID.match(asset_id):
            raise UserError(f"Can't name an asset {asset_id}.")
        target = assets_dir / f"{asset_id}{source.suffix.lower()}"
        shutil.move(str(source), target)
        kind = str(item.get("kind") or ("text" if source.suffix.lower() in (".txt", ".md", ".json") else "file"))
        row = db.insert_asset({
            "id": asset_id, "kind": kind, "path": str(target),
            "project": item.get("project") or job.get("params", {}).get("project"),
            "created": time.time(), "prompt": item.get("prompt") or job.get("params", {}).get("prompt"),
            "params": item.get("params") or job.get("params", {}), "parents": parents,
            "tags": item.get("tags") or [], "ingredient_name": item.get("ingredient_name"),
            "favorite": 1 if item.get("favorite") else 0, "job": job["id"],
            "meta": item.get("meta") or {},
        })
        if kind == "video":
            posters_mod.make(config, row)   # data/assets/<id>.poster.jpg, meta.poster; None if ffmpeg can't
        if kind == "mesh":
            thumbs_mod.queue_make(config, row)   # CPU render in the background: meta.thumb / meta.views
        created.append(row)
    return created


def request_review(config, job_id, review, continuation=None):
    """Park a job for the user: status "waiting" with meta.review {title, images, actions}.
    continuation (params dict) is what create-side code runs when the user answers, via a second queue pass."""
    job = db.get_job(job_id)
    if job is None:
        raise UserError("No such job.")
    meta = dict(job.get("meta") or {})
    meta["review"] = {"title": str(review.get("title") or "Review"),
                      "images": [str(item) for item in (review.get("images") or [])],
                      "actions": [str(item) for item in (review.get("actions") or ["approve", "redo"])]}
    if continuation:
        meta["continuation"] = {"action": str(continuation.get("action") or job["action"]),
                                "params": dict(continuation.get("params") or {})}
    outputs = list(job.get("outputs") or [])   # the review's registered pictures are outputs of this job
    outputs += [str(item) for item in (review.get("images") or []) if str(item) not in outputs]
    db.update_job(job_id, status="waiting", stage=None, meta=meta, outputs=outputs)
    return db.get_job(job_id)


def review(config, job_id, action):
    """POST /api/jobs/<id>/review: answer a waiting job. A job parked with a continuation is re-queued
    (the worker resumes it with the stored params); a job whose run() loop polls resumes in place."""
    job = db.get_job(job_id)
    if job is None:
        raise UserError("No such job.")
    if job["status"] != "waiting":
        raise UserError("This job isn't waiting for a review.")
    review_meta = (job.get("meta") or {}).get("review")
    if not review_meta:
        raise UserError("This job has no review to answer.")
    allowed = review_meta.get("actions") or []
    if action not in allowed:
        raise UserError(f"The review answers are: {', '.join(allowed)}.")
    meta = {key: value for key, value in (job.get("meta") or {}).items() if key != "review"}
    meta["review_choice"] = {"action": str(action), "at": time.time()}
    if "continuation" in meta:
        db.update_job(job_id, status="queued", meta=meta)
        _queue.put(job_id)
    else:
        db.update_job(job_id, status="reviewed", meta=meta)
    return db.get_job(job_id)


def retry(config, job_id):
    """POST /api/jobs/<id>/retry: run a failed or cancelled job again. A job that failed after its review keeps
    its continuation, so it resumes after the review (no second review, no second turnaround run)."""
    job = db.get_job(job_id)
    if job is None:
        raise UserError("No such job.")
    if job["status"] not in ("failed", "cancelled"):
        raise UserError("Only a failed or cancelled job can be retried.")
    db.update_job(job_id, status="queued", stage=None, progress=0.0, error=None, finished=None)
    _queue.put(job_id)
    return db.get_job(job_id)


def _finish_steps(job_id, outcome):
    """The step list as the job ends: running -> done/failed/skipped; on done, todo steps become skipped."""
    entry = _step_state.get(job_id)
    if entry is not None:
        steps = [dict(item) for item in entry["steps"]]
    else:
        job = db.get_job(job_id)
        if job is None:
            return None
        steps = [dict(item) for item in (job.get("steps") or [])]
    now = time.time()
    for item in steps:
        state = item.get("state")
        if state == "running":
            item["state"] = "done" if outcome == "done" else ("skipped" if outcome == "skipped" else "failed")
            item["finished"] = now
            if outcome == "done":
                item["fraction"] = 1.0
        elif state == "todo" and outcome == "done":
            item["state"] = "skipped"
    return steps


def cancelled(job_id):
    """A module that polls (a service, a worker log) checks this between waits: the user asked to stop."""
    return job_id in _cancelled


def cancel(config, job_id):
    """POST /api/jobs/<id>/cancel. A queued/parked job is marked cancelled at once; a running one is
    asked to stop — residency cancels the busy runner op, a one-shot worker process is killed, polling
    modules notice jobs.cancelled() — and the worker lands the "cancelled" status when its run() returns."""
    job = db.get_job(job_id)
    if job is None:
        raise UserError("No such job.")
    if job["status"] not in ("queued", "running", "waiting"):
        raise UserError("This job is already finished.")
    _cancelled.add(job_id)
    log, _, _ = _make_callbacks(config, job_id)
    if job["status"] == "running":
        log("cancel requested")
        manager = residency_mod.get()
        if manager is not None:
            manager.cancel_current()
        oneshot.kill(job_id)
    else:
        db.update_job(job_id, status="cancelled", stage=None, finished=time.time(),
                      error="Cancelled.", steps=_finish_steps(job_id, "skipped"))
        log("cancelled before it ran")
        _module_on_cancel(config, job)
    return db.get_job(job_id)


def _module_on_cancel(config, job):
    """A parked job (waiting on a review) may have started work elsewhere (the characters module's turnaround run):
    the module's optional on_cancel(job, ctx) stops it. Best effort, off the request thread."""
    if job["module"] in CORE_MODULES:
        return
    def stop():
        log, progress, step = _make_callbacks(config, job["id"])
        try:
            api = modules.load_api(modules.manifest_for(job["module"], config))
            if hasattr(api, "on_cancel"):
                api.on_cancel(job, modules.make_ctx(config, job, _job_dir(config, job["id"]), log, progress, step))
        except Exception as error:   # the job is cancelled either way
            log(f"on_cancel: {type(error).__name__}: {error}")
    threading.Thread(target=stop, daemon=True).start()


def log_tail(config, job_id, after=0):
    """GET /api/jobs/<id>/log?after=<byte offset>: the job's log text after that offset (max 64 KB)."""
    if db.get_job(job_id) is None:
        raise UserError("No such job.")
    after = max(0, int(after))
    path = Path(config["jobs_dir"]) / job_id / "job.log"
    try:
        size = path.stat().st_size
        with open(path, "rb") as source:
            source.seek(after)
            data = source.read(LOG_MAX)
    except OSError:
        return {"text": "", "offset": after, "size": 0}
    return {"text": data.decode("utf-8", "replace"), "offset": after + len(data), "size": size}


def typical_seconds(config, job):
    """Median seconds per step name, from this module's past jobs; falls back to the timings table
    (disk/ram->vram of the module's model) for the load step. None per step = first run, no estimate."""
    samples = {}
    for row in db.list_jobs(module=job.get("module"), limit=80):
        if row["id"] == job["id"] or row["status"] not in ("done", "failed", "cancelled"):
            continue
        for item in row.get("steps") or []:
            if item.get("state") in ("done", "failed") and item.get("started") and item.get("finished"):
                seconds = float(item["finished"]) - float(item["started"])
                if seconds >= 0:
                    samples.setdefault(str(item.get("name")), []).append(seconds)
    out = {name: round(statistics.median(values), 1) for name, values in samples.items()}
    if LOAD_STEP not in out:
        manifest = modules.manifest_for(job.get("module") or "", config)
        models = (manifest or {}).get("models") or []
        model = str((models[0] if models else {}).get("id") or "")
        if model:
            values = [float(row["seconds"] or 0) for row in db.list_timings()
                      if row["model"] == model and row["to_state"] == "vram"]
            if values:
                out[LOAD_STEP] = round(statistics.median(values), 1)
    return out


def decorate(config, job):
    """The job row the UI reads: per-step typical_seconds plus the remaining eta_seconds."""
    if job is None:
        return None
    typical = typical_seconds(config, job) if job.get("steps") else {}
    steps = []
    for item in job.get("steps") or []:
        step = dict(item)
        step["typical_seconds"] = typical.get(str(item.get("name")))
        steps.append(step)
    job["steps"] = steps
    job["eta_seconds"] = None
    if job["status"] == "done":
        job["eta_seconds"] = 0.0
    elif job["status"] in ("queued", "running"):
        total, known = 0.0, True
        for item in steps:
            name = str(item.get("name"))
            typical_value = typical.get(name)
            if item.get("state") == "running":
                if typical_value is None:
                    known = False
                else:
                    elapsed = time.time() - float(item.get("started") or time.time())
                    total += max(0.0, typical_value - elapsed)
            elif item.get("state") == "todo":
                if typical_value is None:
                    known = False
                else:
                    total += typical_value
        job["eta_seconds"] = round(total, 1) if known else None
    return job


def run_job(config, job_id):
    """Run one queued job end to end: the module's run() on the worker thread, then register its outputs.
    A job parked for review ("waiting") or cancelled is skipped; a review's answer re-queues it as a
    continuation pass. The step list lands done/skipped/failed with the job's own outcome."""
    job = db.get_job(job_id)
    if job is None:
        return
    if job["status"] != "queued":
        return  # parked for a review, cancelled, or finished on a pass we didn't take
    _active["job"] = job_id
    log, progress, step = _make_callbacks(config, job_id)
    db.update_job(job_id, status="running", started=time.time(), stage="start", progress=0.0)
    _progress_state[job_id] = (time.time(), "start")
    _step_state.pop(job_id, None)
    job = db.get_job(job_id)
    continuation = (job.get("meta") or {}).get("continuation")
    if continuation:  # the review was answered: this queue pass runs the module's stored continuation
        job = {**job, "action": str(continuation.get("action") or job["action"]),
               "params": dict(continuation.get("params") or {})}
        db.update_job(job_id, action=job["action"])
        log(f"job {job_id}: continuation after review")
    try:
        manifest = modules.manifest_for(job["module"], config)
        ctx = modules.make_ctx(config, job, _job_dir(config, job_id), log, progress, step)
        if job["module"] in CORE_MODULES:  # core features (scenes export) run here, no residency, no GPU
            log(f"job {job_id}: {job['module']}/{job['action']}")
            outputs = scenes_mod.export(job, ctx)
        else:
            api = modules.load_api(manifest)
            ctx.residency = residency_mod.get()  # modules run models through the residency manager
            log(f"job {job_id}: {job['module']}/{job['action']}")
            outputs = api.run(job, ctx)
        if not isinstance(outputs, list):
            raise UserError(f"Module '{job['module']}' run() must return a list of output dicts.")
        assets = register_outputs(config, job, outputs, first_index=len(job.get("outputs") or []))
        outputs_list = [*(job.get("outputs") or []), *[asset["id"] for asset in assets]]
        db.update_job(job_id, status="done", stage=None, progress=1.0, outputs=outputs_list,
                      finished=time.time(), steps=_finish_steps(job_id, "done"))
        log(f"done: {len(assets)} asset(s)")
    except ReviewPaused as pause:
        log(f"waiting for review: {(pause.review or {}).get('title', '')}")
    except UserError as error:
        stopped = job_id in _cancelled
        db.update_job(job_id, status="cancelled" if stopped else "failed", stage=None,
                      error="Cancelled." if stopped else str(error)[:300], finished=time.time(),
                      steps=_finish_steps(job_id, "skipped" if stopped else "failed"))
        log(f"{'cancelled' if stopped else 'failed'}: {error}")
    except Exception as error:  # a worker that died would leave every later job waiting in the queue
        stopped = job_id in _cancelled
        db.update_job(job_id, status="cancelled" if stopped else "failed", stage=None,
                      error="Cancelled." if stopped else f"{type(error).__name__}: {error}"[:300],
                      finished=time.time(), steps=_finish_steps(job_id, "skipped" if stopped else "failed"))
        log(f"{'cancelled' if stopped else 'failed'}: {type(error).__name__}: {error}")
    finally:
        _progress_state.pop(job_id, None)
        _step_state.pop(job_id, None)
        _cancelled.discard(job_id)
        _active["job"] = None


def worker_loop(config):
    """Drain the queue forever; one job at a time is the whole point. An empty queue is when recorded intents get their turn."""
    while True:
        job_id = _queue.get()
        try:
            run_job(config, job_id)
        except Exception as error:
            db.update_job(job_id, status="failed", stage=None, error=f"worker: {type(error).__name__}: {error}"[:300], finished=time.time())
        if _queue.empty() and residency_mod.get() is not None:
            residency_mod.get().queue_drained()


def start(config):
    """Start the single worker thread (daemon: it dies with the server)."""
    global _worker
    if _worker is None:
        _worker = threading.Thread(target=worker_loop, args=(config,), daemon=True, name="studio-worker")
        _worker.start()
    return _worker


def recover():
    """After a restart: a job parked at a review with a stored continuation keeps waiting (answering it re-queues
    the continuation, which needs nothing from the old process); a queued job that never started is queued again.
    Anything that was mid-run died with the old process and is reported as failed."""
    for job in db.list_jobs(limit=1000000):
        meta = job.get("meta") or {}
        if job["status"] == "waiting" and meta.get("review") and meta.get("continuation"):
            continue
        if job["status"] == "queued" and not job.get("started"):
            _queue.put(job["id"])
            continue
        if job["status"] in ("running", "queued", "waiting", "reviewed"):
            db.update_job(job["id"], status="failed", stage=None, finished=None,
                          error="The server restarted before this finished. Run it again.")
