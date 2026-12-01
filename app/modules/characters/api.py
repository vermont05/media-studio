"""The characters module: an adapter to the turnaround app (box.toml's [services.turnaround]). The app keeps
its own runs, pose review and rigging for now; this module talks to it the way its own page does —
analyze the sheet, queue the run, follow it, then bring the finished GLBs into this library.

Request flow: POST /api/analyze (the sheet's bytes) → POST /api/generate (the Generate form's body, with the
view labels the analysis suggested) → GET /api/runs polled until the run is done (an A-pose run waits in
"review": the job approves it, which is what the page's Review button does) → GET /runs/<run>/<file> per GLB.

Two more actions keep the app's rigging reachable from the library (both take one of its mesh assets):
autorig GETs /api/rigged/<run>/<file>, which builds the rigged model with its starter animations, and
export_clips POSTs /api/export-clips {run, file, clips} to bake up to 50 Mixamo library clips into the
rigged model; both land the app's answer as a new mesh asset under the model they came from. A mesh the
user uploaded has no run behind it, so the first rig asks the app to import it (POST /api/import-mesh,
raw GLB bytes + X-Filename/X-Name/X-Turn): the answer's run and file go into the asset's meta, and the
model is rigged the same way a generated one is.
"""
import base64
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

from studio import jobs
from studio.errors import UserError

MAX_EXPORT_CLIPS = 50                # the turnaround app's own limit on one export
CLIP_ID = re.compile(r"^[0-9a-f]{32}$")   # a Mixamo clip's id, as the app spells it
MARKERS8 = ("chin", "groin", "LeftElbow", "RightElbow", "LeftWrist", "RightWrist", "LeftKnee", "RightKnee")
# The eight rig markers the app's /api/rig-markers builds a skeleton from (the app's MARKERS list, model x/y)
ENGINES = ("auto", "pixal3d", "multiview")
STYLES = ("hybrid", "inferred", "projection")
POSES = ("drawn", "apose", "apose_view")   # apose_view: A-pose in the picture's own perspective, built with Pixal3D
APOSES = ("apose", "apose_view")
LABELS = ("front", "left", "back", "right", "skip")
REDRAW_TARGETS = ("apose_view", "apose_four", "threequarter")   # the wizard's pose-only runs (the app's /api/redraw)
REDRAW_LABELS = {"apose_view": "A-pose, same angle", "apose_four": "A-pose sheet", "threequarter": "¾ view, A-pose"}
VIEWS = ("threequarter",)   # a picture's own turn: "threequarter" makes the run use the single-picture route
THREEQUARTER_YAW = 40.0     # the angle /api/redraw draws a ¾ view at, and the run turns the model back by
FACINGS = (0, 90, 180, 270)   # how far an uploaded model is turned from the front, as the app's import turns it
MAX_SHEET = 40 * 1024 * 1024   # the turnaround app's own image limit
MAX_NAME = 60
MAX_KEEP = 500
TIMEOUT = 3600                 # a full turnaround run (pose, shape, paint, rig) fits well inside this
POLL_SECONDS = 5.0


def service(ctx):
    """The turnaround app's address (box.toml's [services.turnaround] url)."""
    entry = (ctx.config.get("services") or {}).get("turnaround") or {}
    url = str(entry.get("url") or "")
    if not url:
        raise UserError("box.toml has no [services.turnaround] url.")
    return url


def _open(request, timeout=30):
    """One HTTP call to the borrowed app, with its own error messages."""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        note = error.read().decode("utf-8", "replace")[:300]
        try:
            note = json.loads(note).get("error") or note
        except ValueError:
            pass
        raise UserError(f"The turnaround app answered {error.code}: {note}")
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
        raise UserError(f"The turnaround app didn't answer ({getattr(error, 'reason', error)}).")


def get_json(ctx, path, timeout=30):
    body = _open(urllib.request.Request(service(ctx) + path, headers={"Accept": "application/json"}), timeout=timeout)
    return json.loads(body)


def post_json(ctx, path, payload, timeout=30):
    request = urllib.request.Request(service(ctx) + path, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    return json.loads(_open(request, timeout=timeout))


def post_bytes(ctx, path, data, headers=None, timeout=120):
    """The analyze route takes the raw image bytes, exactly as the page posts a pasted picture; import-mesh
    takes a model's bytes with its own X-Filename / X-Name / X-Turn headers."""
    request = urllib.request.Request(service(ctx) + path, data=data, headers=headers or {})
    return json.loads(_open(request, timeout=timeout))


def get_bytes(ctx, path, timeout=120):
    return _open(urllib.request.Request(service(ctx) + path), timeout=timeout)


def default_labels(analysis):
    """The view labels the app's own analysis suggests for each cut-out figure."""
    labels = {}
    for figure in analysis.get("figures") or []:
        file, label = str(figure.get("file") or ""), str(figure.get("label") or "skip")
        if file and label in LABELS:
            labels[file] = label
    if "front" not in labels.values():
        raise UserError("This sheet has no Front view. Label one in the turnaround app, then run it there.")
    return labels


def model_file(asset):
    """The run's model file a mesh asset came from ("rigged/<file>" is the app's rigged subfolder)."""
    version = str((asset.get("meta") or {}).get("version") or "")
    return version.split("/", 1)[1] if version.startswith("rigged/") else version


def import_mesh(ctx, asset, turn=0):
    """A model this box uploaded, posted to the app's /api/import-mesh: the app files it as a run of its own
    (normalised into the frame its rig code reads) and the asset's meta remembers that run, so every later
    rig on this model reuses it. Returns (asset, run, model file)."""
    path = Path(str(asset["path"]))
    if not path.is_file():
        raise UserError("That model is no longer on this box.")
    source = str((asset.get("params") or {}).get("source") or "")  # the file name the user uploaded, kept at upload
    name = str(asset.get("prompt") or Path(source).stem or path.stem)[:MAX_NAME]
    headers = {"X-Filename": quote(path.name), "X-Name": quote(name or path.stem), "X-Turn": str(int(turn))}
    answer = post_bytes(ctx, "/api/import-mesh", path.read_bytes(), headers, timeout=600)
    run, file = str(answer.get("run") or ""), str(answer.get("file") or "")
    if not run or not file.endswith(".glb"):
        raise UserError("The turnaround app didn't import the model.")
    meta = {**(asset.get("meta") or {}), "turnaround_run": run, "version": file, "source": "import", "turn": int(turn)}
    ctx.log(f"imported the uploaded model as turnaround run {run} ({file})")
    asset = ctx.db.update_asset(asset["id"], meta=meta)
    return asset, run, file


def facing_degrees(value):
    """The panel's facing choice as the app counts it: how far the model is turned from the front.
    Anything off the four settings counts as facing the front."""
    try:
        degrees = int(value)
    except (TypeError, ValueError):
        return 0
    return degrees if degrees in FACINGS else 0


def uploaded_turn(asset):
    """The facing an upload recorded in the asset's tags ("turn-90"): the tag is the one field a panel can
    write on an asset it uploaded, so that is where the model's facing survives a reload. A model the
    studio already turned (meta.turned) faces the front as it stands: its file was rotated, so importing
    it must not rotate it a second time."""
    if "turned" in (asset.get("meta") or {}):
        return 0
    for tag in asset.get("tags") or []:
        if str(tag).startswith("turn-"):
            return facing_degrees(str(tag)[len("turn-"):])
    return 0


def turnaround_mesh(ctx, inputs, turn=None):
    """The one mesh asset a rig job runs on, as the app addresses it: (asset, run, model file).
    An uploaded GLB has no run behind it yet: it gets one from /api/import-mesh here, once — the run and
    the model file land in the asset's meta, so the next rig on this model reads them from the library."""
    ids = list(inputs or [])
    if len(ids) != 1:
        raise UserError("Rigging a model and baking clips each take exactly one model.")
    asset = ctx.db.get_asset(ids[0])
    if asset is None or asset["kind"] != "mesh":
        raise UserError("This takes a 3D model asset.")
    meta = asset.get("meta") or {}
    run, file = str(meta.get("turnaround_run") or ""), model_file(asset)
    if not run or not file.endswith(".glb"):
        degrees = uploaded_turn(asset) if turn is None else facing_degrees(turn)
        if "turned" in meta:
            degrees = 0   # the upload panel's select still reads "facing away"; the file was already turned
        return import_mesh(ctx, asset, degrees)
    return asset, run, file


def turn_run(ctx, run, file, degrees):
    """The studio's Turn button on a model the app imported: the app turns its copy of the model the same
    way (its closed shape with it) and sets the rig, the rigged copies and the marker picture aside —
    they were built facing the old way, and Rig it rebuilds them from the turned model."""
    return post_json(ctx, "/api/turn-model", {"run": run, "file": file, "degrees": int(degrees)}, timeout=120)


CLIP_NAMES = {}   # clip id -> its library name, from the app's index (one read per process)

def clip_names(ctx, ids):
    """The library names behind clip ids, from the app's own index (cached: it is one 276 KB read)."""
    if any(item not in CLIP_NAMES for item in ids):
        try:
            index = get_json(ctx, "/mixamo-clips/index.json")
        except UserError as error:
            ctx.log(f"the app's clip index didn't answer ({error}); naming clips by their ids")
            index = []
        CLIP_NAMES.update({str(item.get("id")): str(item.get("name") or item.get("id"))
                           for item in index if isinstance(item, dict) and item.get("id")})
    return [CLIP_NAMES.get(item) or item for item in ids]


def picture_input(body, ctx, what):
    """The one image asset a wizard action runs on, checked the way from_sheet checks its sheet."""
    inputs = list(body.get("inputs") or [])
    if len(inputs) != 1:
        raise UserError(what)
    asset = ctx.db.get_asset(inputs[0])
    if asset is None or asset["kind"] != "image":
        raise UserError("This takes an image asset.")
    path = Path(str(asset["path"]))
    if not path.is_file():
        raise UserError("That picture is no longer on this box.")
    if path.stat().st_size > MAX_SHEET:
        raise UserError(f"The turnaround app accepts pictures up to {MAX_SHEET // 2**20} MB.")
    return asset


def view_choice(body, meta):
    """The picture's own turn, as the wizard recorded it in the asset's meta: "threequarter" is a picture drawn as a
    ¾ view (one picture showing the front and the side), with the angle it was drawn at. body wins over the meta,
    so a panel can ask for a route the asset doesn't record."""
    view = str(body.get("view") if body.get("view") is not None else (meta.get("view") or ""))
    if view not in ("",) + VIEWS:
        raise UserError("That picture's view option isn't known.")
    yaw = body.get("view_yaw") if body.get("view_yaw") is not None else meta.get("view_yaw")
    try:
        view_yaw = None if yaw is None else float(yaw)
    except (TypeError, ValueError):
        raise UserError("That picture's turn isn't a number.")
    posed = bool(body.get("posed") if body.get("posed") is not None else meta.get("posed"))
    return view, view_yaw, posed


def analyze_picture(ctx, params):
    """What the app's own analysis sees in one picture: how many figures, which views. The answer is a question
    about a picture, not a new asset, so it lands in the job's meta where the wizard's panel reads it."""
    asset = ctx.db.get_asset((params.get("inputs") or [""])[0])
    if asset is None or not Path(str(asset["path"])).is_file():
        raise UserError("The picture this job was made from is gone. Pick it again.")
    if ctx.step is not None:
        ctx.step("Send picture")
    ctx.progress("reading the picture", 0.0)
    analysis = post_bytes(ctx, "/api/analyze", Path(str(asset["path"])).read_bytes())
    figures = [{"file": str(item.get("file") or ""), "label": str(item.get("label") or "skip")}
               for item in (analysis.get("figures") or [])]
    if ctx.step is not None:
        ctx.step("Read views")
    counts = {}
    for item in figures:
        counts[item["label"]] = counts.get(item["label"], 0) + 1
    ctx.db.update_job(ctx.job["id"], meta={**(ctx.job.get("meta") or {}), "analysis": {
        "figures": figures, "count": len(figures), "has_front": "front" in counts, "labels": counts}})
    ctx.progress("the picture is read", 1.0)
    return []


def redraw_pictures(ctx, params, result, answer, asset):
    """The redraw's pictures, as the app serves them: a four-view redraw keeps its one canvas (one sheet picture),
    a single-figure redraw comes back as its cut-out. One image asset, carrying what the wizard needs next:
    in A-pose, a ¾ view at N degrees, the source picture, and the run that made it."""
    target = str(params.get("target") or "")
    listed = [str(item.get("name") or "") for item in (result.get("views") or [])]
    files = ["pose/four.png"] if target == "apose_four" else [f"views/{listed[0]}.png"] if listed else []
    outputs = []
    for name in files:
        data = get_bytes(ctx, f"/runs/{quote(result.get('name') or '')}/{name}")
        target_path = Path(ctx.job_dir) / f"{Path(name).name}"
        target_path.write_bytes(data)
        outputs.append({"kind": "image", "path": str(target_path), "prompt": str(asset.get("prompt") or ""),
                        "params": {"action": "redraw", "target": target, "labels": params.get("labels"),
                                   "keep": params.get("keep"), "inputs": [asset["id"]]},
                        "meta": {"turnaround_run": result.get("name"), "label": REDRAW_LABELS.get(target, "redraw"),
                                 "posed": True, "view": "threequarter" if target == "threequarter" else None,
                                 "view_yaw": answer.get("view_yaw"), "parent": asset["id"],
                                 "turnaround_target": target, "source": "redraw", "bytes": len(data)},
                        "tags": ["wizard redraw"]})
    if not outputs:
        raise UserError("The redraw finished without a picture to bring back.")
    if ctx.step is not None:
        ctx.step("Import")
    ctx.progress("imported into the library", 1.0)
    return outputs


def redraw_picture(ctx, job, params):
    """One wizard redraw: the app's pose-only run re-poses this picture (no review gate — the wizard asks the user),
    and the result comes back as an image asset, so going Back never loses a step's work."""
    asset = ctx.db.get_asset((params.get("inputs") or [""])[0])
    if asset is None or not Path(str(asset["path"])).is_file():
        raise UserError("The picture this job was made from is gone. Pick it again.")
    service(ctx)
    if ctx.step is not None:
        ctx.step("Send picture")
    ctx.progress("sending the picture", 0.0)
    analysis = post_bytes(ctx, "/api/analyze", Path(str(asset["path"])).read_bytes())
    upload_id = str(analysis.get("id") or "")
    if not upload_id:
        raise UserError("The turnaround app didn't accept the picture.")
    body = {"id": upload_id, "labels": params.get("labels") or default_labels(analysis),
            "target": params.get("target"), "name": params.get("name") or ""}
    if params.get("keep"):
        body["keep"] = params["keep"]
    if ctx.step is not None:
        ctx.step("Queue run")
    stop_if_cancelled(ctx, job)   # last moment before a run exists on the turnaround app
    ctx.progress("queued in the turnaround app", 0.1)
    answer = post_json(ctx, "/api/redraw", body)
    run_name = str(answer.get("run") or "")
    if not run_name:
        raise UserError("The turnaround app didn't start the redraw.")
    ctx.log(f"turnaround redraw: {run_name} ({params.get('target')})")
    result = await_run(ctx, job, run_name, params)
    return redraw_pictures(ctx, params, result, answer, asset)


def create(action, body, ctx):
    """from_sheet takes one sheet image plus the Generate form's choices; export_clips/autorig take one of
    this module's mesh assets (the app's run for it is in the asset's meta). The wizard's two: `analyze` reads one
    picture's views (its answer is the job's meta), `redraw` re-poses one picture with the app's pose-only run."""
    if action == "analyze":
        asset = picture_input(body, ctx, "Reading a picture's views takes exactly one image.")
        return {"inputs": [asset["id"]]}
    if action == "redraw":
        asset = picture_input(body, ctx, "A redraw takes exactly one picture.")
        target = str(body.get("target") or "")
        if target not in REDRAW_TARGETS:
            raise UserError("That redraw option isn't known.")
        # The labels are optional: a redraw with none gets the view labels the app's own analysis suggests for this picture.
        labels = body.get("labels")
        if labels is not None and (not isinstance(labels, dict)
                                  or any(str(label) not in LABELS for label in labels.values())):
            raise UserError("The view labels aren't readable. Read the picture again.")
        return {"inputs": [asset["id"]], "target": target,
                "labels": {str(key): str(value) for key, value in (labels or {}).items()},
                "keep": str(body.get("keep") or "")[:MAX_KEEP], "name": str(body.get("name") or "").strip()[:MAX_NAME]}
    if action == "export_clips":
        asset, run, file = turnaround_mesh(ctx, body.get("inputs"))
        clips = body.get("clips")
        if not isinstance(clips, list) or not 1 <= len(clips) <= MAX_EXPORT_CLIPS \
                or not all(isinstance(item, str) and CLIP_ID.fullmatch(item) for item in clips):
            raise UserError(f"Pick between 1 and {MAX_EXPORT_CLIPS} library clips.")
        return {"inputs": [asset["id"]], "run": run, "file": file,
                "clips": list(dict.fromkeys(clips)), "name": str(asset.get("prompt") or "")}
    if action == "autorig":
        # No turn in the request means the model's own facing: the tag the upload panel recorded.
        turn = body.get("turn")
        asset, run, file = turnaround_mesh(ctx, body.get("inputs"), turn)
        if (asset.get("meta") or {}).get("rigged"):
            raise UserError("This model is already rigged.")
        params = {"inputs": [asset["id"]], "run": run, "file": file,
                  # the run's rig version (bumped by a marker rig or a reset): the same version = the same rig, so a second
                  # Rig it click hands back the finished job (REUSE_DONE) instead of queueing another
                  "rig_version": str(find_run(ctx, run).get("rig_version") or "")}
        if turn is not None:
            params["turn"] = facing_degrees(turn)
        if isinstance(body.get("humanoid"), bool):
            params["humanoid"] = body["humanoid"]   # the stepper's answer, recorded with the rig
        return params
    if action == "rig_markers":
        # The stepper's "Place points" path: the user's eight points on the model's front view, sent to the
        # app's /api/rig-markers; the app builds the skeleton from them and rebuilds the rigged GLB with it.
        asset, run, file = turnaround_mesh(ctx, body.get("inputs"))
        markers = body.get("markers")
        if not isinstance(markers, dict) or any(
                not (isinstance(markers.get(key), list) and len(markers[key]) == 2
                     and all(isinstance(part, (int, float)) for part in markers[key])) for key in MARKERS8):
            raise UserError("Place all eight markers first.")
        params = {"inputs": [asset["id"]], "run": run, "file": file,
                  "markers": {key: [float(markers[key][0]), float(markers[key][1])] for key in MARKERS8}}
        if isinstance(body.get("humanoid"), bool):
            params["humanoid"] = body["humanoid"]
        return params
    if action != "from_sheet":
        raise UserError(f"characters has no action {action}.")
    inputs = list(body.get("inputs") or [])
    if len(inputs) != 1:
        raise UserError("Make a character from this sheet takes exactly one image.")
    asset = ctx.db.get_asset(inputs[0])
    if asset is None or asset["kind"] != "image":
        raise UserError("A character starts from an image asset (a turnaround sheet).")
    path = Path(str(asset["path"]))
    if not path.is_file():
        raise UserError("That sheet is no longer on this box.")
    if path.stat().st_size > MAX_SHEET:
        raise UserError(f"The turnaround app accepts sheets up to {MAX_SHEET // 2**20} MB.")
    engine = str(body.get("engine") or "auto")
    if engine not in ENGINES:
        raise UserError("That 3D method isn't known.")
    styles = body.get("styles") or ["hybrid"]
    if not isinstance(styles, list) or not styles or any(style not in STYLES for style in styles):
        raise UserError("Choose at least one texture style (hybrid, inferred, projection).")
    pose = str(body.get("pose") or "apose")
    if pose not in POSES:
        raise UserError("That pose option isn't known.")
    view, view_yaw, posed = view_choice(body, asset.get("meta") or {})
    return {"inputs": inputs, "name": str(body.get("name") or "").strip()[:MAX_NAME],
            "engine": engine, "styles": [style for style in STYLES if style in styles],
            "pose": pose, "keep": str(body.get("keep") or "")[:MAX_KEEP],
            # a wizard picture: already in A-pose (the hands may be replaced) and/or drawn as a ¾ view (a known turn)
            "posed": posed, "view": view or None, "view_yaw": view_yaw,
            "hands": hand_options(body.get("hands")) if (pose in APOSES or posed) else None,
            # Pixal3D runs: its own texture, exactly as EM680 makes it, unless the SUPRA-Tex repaint is asked for
            "texture": "supratex" if body.get("texture") == "supratex" else "native",
            # the stepper's humanoid answer (step 2's, asked from the analysis): it rides along with the
            # model it made, so the Model step reads it back as "the humanoid check"
            "humanoid": body.get("humanoid") if isinstance(body.get("humanoid"), bool) else None}


# The user's approved hand-replacement defaults (5 fingers, thickness 1.6); ranges as the turnaround app checks them.
HAND_DEFAULTS = {"fingers": 5, "thickness": 1.6, "wrist": 1.0, "smooth": 1.5}
HAND_RANGES = {"thickness": (1.0, 2.0), "wrist": (0.8, 1.4), "smooth": (0.0, 3.0)}


def hand_options(value):
    """Checked hand options, or None to keep the drawn hands (the turnaround app re-checks them too)."""
    if value is None or value is False:
        return None
    if not isinstance(value, dict):
        raise UserError("The hand options aren't readable.")
    fingers = int(value.get("fingers", 5)) if str(value.get("fingers", 5)) in ("4", "5") else None
    if fingers is None:
        raise UserError("Hands have 4 or 5 fingers.")
    options = {"fingers": fingers}
    for name, (low, high) in HAND_RANGES.items():
        try:
            number = float(value.get(name, HAND_DEFAULTS[name]))
        except (TypeError, ValueError):
            raise UserError(f"The hand {name} isn't a number.")
        if not low <= number <= high:
            raise UserError(f"The hand {name} must be between {low} and {high}.")
        options[name] = round(number, 2)
    return options


REUSE_DONE = ("autorig",)   # see studio/jobs.find_active_twin


def steps_for(action, params):
    """The steps a from_sheet job will really show, for the route its options pick (the manifest lists every step any
    route can take). Mirrors the turnaround app's generate()/process(); None keeps the manifest's list."""
    if action == "redraw":   # the wizard's pose-only run: the pose step is the whole job
        return ["Send picture", "Queue run", "Draw A-pose", "Import"]
    if action == "analyze":
        return ["Send picture", "Read views"]
    if action == "rig_markers":
        return ["Send markers", "Build rig", "Import"]
    if action != "from_sheet":
        return None
    engine, pose = params.get("engine") or "auto", params.get("pose") or "apose"
    if pose == "apose_view":
        engine = "pixal3d"
    if params.get("view") == "threequarter":
        engine = "pixal3d"   # a ¾ picture is one picture: Pixal3D builds the whole body from it
    if pose == "drawn" and engine == "auto":
        engine = None   # one picture -> Pixal3D, a sheet -> multi-view: known only once the sheet is read
    redraw = pose in APOSES
    supratex = params.get("texture") == "supratex"
    hands = bool(params.get("hands")) and (redraw or params.get("posed")) and (engine != "pixal3d" or supratex)
    steps = ["Send sheet", "Queue run"]
    if redraw:
        steps += ["Draw A-pose", "Review A-pose"]
    if engine == "pixal3d":
        steps += ["Shape"] + (["Hands", "Paint"] if hands else ["Paint"] if supratex else [])
        steps += ["Rig"]
    elif engine == "multiview":
        steps += ["Shape", "Paint"] + (["Hands"] if hands else []) + (["Rig"] if redraw else [])
    else:
        steps += ["Shape", "Paint", "Rig"]
    return steps + ["Import"]


def step_for(stage):
    """The turnaround app's stage word as this job's step name (the manifest's steps use these)."""
    word = str(stage or "").strip().lower()
    for needle, name in (("pose", "Draw A-pose"), ("review", "Review A-pose"), ("shape", "Shape"),
                         ("paint", "Paint"), ("hand", "Hands"), ("rig", "Rig")):
        if needle in word:
            return name
    return ""


def find_run(ctx, name):
    """One run as the app describes it, straight out of GET /api/runs."""
    for run in get_json(ctx, "/api/runs").get("runs") or []:
        if run.get("name") == name:
            return run
    raise UserError(f"The turnaround app no longer lists the run {name}.")


def pause_for_pose_review(ctx, job, run_name, run, params):
    """The turnaround A-pose review, done as a real review: import the pose views as image assets,
    park the job (status waiting — the worker is released, the queue continues), and store the
    continuation pass that posts the user's approve/redo to /api/pose."""
    if ctx.step is not None:
        ctx.step("Review A-pose")
    outputs = []
    for view in run.get("views") or []:
        name = str(view.get("name") or "")
        if not name:
            continue
        data = get_bytes(ctx, f"/runs/{run_name}/views/{name}.png")
        target = Path(ctx.job_dir) / f"pose-{name}.png"
        target.write_bytes(data)
        outputs.append({"kind": "image", "path": str(target), "prompt": f"A-pose view: {name}",
                        "params": {"source": "pose review", "run": run_name, "view": name},
                        "tags": ["pose review"]})
    if not outputs:
        raise UserError("The turnaround app listed no pose views to review.")
    registered = jobs.register_outputs(ctx.config, job, outputs, first_index=len(job.get("outputs") or []))
    review = {"title": "Check the A-pose views", "images": [item["id"] for item in registered],
              "actions": ["approve", "redo"]}
    jobs.request_review(ctx.config, job["id"], review,
                        {"action": "after_pose_review", "params": {**params, "run_name": run_name, "reviewed": True}})
    ctx.log("pose views imported; the job waits for the user's review")
    raise jobs.ReviewPaused(review)


def on_cancel(job, ctx):
    """The studio cancelled a job parked at its A-pose review: cancel the turnaround run waiting there too."""
    continuation = (job.get("meta") or {}).get("continuation") or {}
    name = str((continuation.get("params") or {}).get("run_name") or "")
    if name:
        post_json(ctx, "/api/cancel", {"run": name})
        ctx.log(f"cancelled the turnaround run {name}")


def stop_if_cancelled(ctx, job, run_name=None):
    """The user pressed Cancel: stop here, and cancel the turnaround run this job follows (run_name), if any."""
    from studio import jobs as jobs_mod
    if jobs_mod.cancelled(job["id"]):
        if run_name:   # the turnaround run is building: stop it there too (its current step is killed)
            try:
                post_json(ctx, "/api/cancel", {"run": run_name})
            except UserError as error:
                ctx.log(f"cancelling the turnaround run: {error}")
        raise UserError("Cancelled.")


def await_run(ctx, job, name, params):
    """Follow the run to its end, reporting its stage. An A-pose run that reaches "review" pauses the
    job for the user (see pause_for_pose_review); a continuation pass answers it and continues here."""
    started = time.time()
    while True:
        run = find_run(ctx, name)
        status = str(run.get("status") or "")
        stage = str(run.get("stage") or "")
        step_name = step_for(stage)
        if ctx.step is not None and step_name:
            ctx.step(step_name, detail=stage, fraction=0.5)
        ctx.progress(f"turnaround: {stage}" if stage else f"turnaround: {status}", 0.5)
        if status == "review":
            pause_for_pose_review(ctx, job, name, run, params)
        if status == "done":
            return run
        if status == "failed":
            raise UserError(str(run.get("error") or "The turnaround run failed."))
        if time.time() - started > TIMEOUT:
            raise UserError(f"The turnaround run passed the {TIMEOUT // 60} minute limit.")
        stop_if_cancelled(ctx, job, name)
        time.sleep(POLL_SECONDS)


def import_glbs(ctx, job, run_name, result, params):
    """The finished run's GLBs, downloaded and returned as mesh outputs (the Reuse params travel with them)."""
    inputs = list(params.get("inputs") or [])
    outputs = []
    for version in result.get("versions") or []:
        file, label = str(version.get("file") or ""), str(version.get("label") or "model")
        if not file.endswith(".glb"):
            continue
        data = get_bytes(ctx, f"/runs/{run_name}/{file}")
        target = Path(ctx.job_dir) / Path(file).name  # the run's own file name, so two styles never collide
        target.write_bytes(data)
        outputs.append({"kind": "mesh", "path": str(target), "prompt": str(params.get("name") or ""),
                        "params": {"action": "from_sheet", "name": params.get("name"),
                                   "engine": params.get("engine"), "styles": params.get("styles"),
                                   "pose": params.get("pose"), "keep": params.get("keep"), "inputs": inputs,
                                   "posed": params.get("posed"), "view": params.get("view"),
                                   "view_yaw": params.get("view_yaw"), "texture": params.get("texture"),
                                   "humanoid": params.get("humanoid")},
                        "meta": {"turnaround_run": run_name, "label": label, "version": file,
                                 "companion": label.strip().lower() == "shape",   # the bare shape: never the current model
                                 "bytes": len(data), "engine": result.get("engine")}})
    if not outputs:
        raise UserError("The turnaround run finished without a model to import.")
    # The rigged model with its starter animations: the pipeline builds it for the textured version
    # (rigged/<file>); /api/rigged returns it, building it first if needed (about a minute).
    textured = [item for item in outputs if item["meta"]["label"].lower() != "shape"] or outputs
    for item in (textured[:1] if params.get("rig") else []):   # only when the caller asked for the rig
        file = item["meta"]["version"]
        try:
            ctx.progress("fetching the rigged model with animations", 0.95)
            data = get_bytes(ctx, f"/api/rigged/{run_name}/{file}", timeout=600)
        except UserError as error:
            ctx.log(f"no rigged model: {error}")
            continue
        target = Path(ctx.job_dir) / f"rigged-{Path(file).name}"
        target.write_bytes(data)
        outputs.append({"kind": "mesh", "path": str(target), "prompt": item["prompt"], "params": item["params"],
                        "meta": {**item["meta"], "label": "Rigged + animations", "rigged": True, "animated": True,
                                 "version": f"rigged/{file}", "bytes": len(data)}})
    if ctx.step is not None:
        ctx.step("Import")
    ctx.progress("imported into the library", 1.0)
    return outputs


def export_clips(ctx, params):
    """The rigged model with the picked library clips baked in, as a new mesh asset under the model it came from."""
    run, file = str(params.get("run") or ""), str(params.get("file") or "")
    clips = list(params.get("clips") or [])
    parent = ctx.db.get_asset((params.get("inputs") or [""])[0]) or {}
    if ctx.step is not None:
        ctx.step("Send clips")
    ctx.progress(f"sending {len(clips)} clips to the turnaround app", 0.1)
    names = clip_names(ctx, clips)
    if ctx.step is not None:
        ctx.step("Bake clips")
    ctx.progress("baking the clips into the rigged model", 0.3)
    # The app builds the rigged model first when it has to, then bakes the clips: about a minute for both.
    answer = post_json(ctx, "/api/export-clips", {"run": run, "file": file, "clips": clips}, timeout=900)
    url = str(answer.get("url") or "")
    if not url.startswith("runs/"):
        raise UserError("The turnaround app returned no exported model.")
    data = get_bytes(ctx, f"/{url}", timeout=600)
    target = Path(ctx.job_dir) / f"clips-{Path(url).name}"
    target.write_bytes(data)
    meta = {**(parent.get("meta") or {}), "label": f"Rigged + {len(clips)} clips", "rigged": True,
            "animated": True, "turnaround_run": run, "version": f"rigged/{Path(url).name}",
            "clips": names, "bytes": len(data)}
    if ctx.step is not None:
        ctx.step("Import")
    ctx.progress("imported into the library", 1.0)
    return [{"kind": "mesh", "path": str(target), "prompt": str(parent.get("prompt") or ""),
             "params": {"action": "export_clips", "run": run, "file": file, "clips": clips,
                        "name": (parent.get("params") or {}).get("name"),
                        "humanoid": params.get("humanoid"),
                        "inputs": list(params.get("inputs") or [])},
             "meta": meta, "tags": ["rigged", "mixamo"]}]


def autorig(ctx, params):
    """One of the app's models rigged with its starter animations: GET /api/rigged builds it (about a minute)."""
    run, file = str(params.get("run") or ""), str(params.get("file") or "")
    parent = ctx.db.get_asset((params.get("inputs") or [""])[0]) or {}
    if ctx.step is not None:
        ctx.step("Rig")
    ctx.progress("rigging in the turnaround app (the first time takes about a minute)", 0.2)
    data = get_bytes(ctx, f"/api/rigged/{quote(run)}/{quote(file)}", timeout=900)
    target = Path(ctx.job_dir) / f"rigged-{Path(file).name}"
    target.write_bytes(data)
    meta = {**(parent.get("meta") or {}), "label": "Rigged + animations", "rigged": True, "animated": True,
            "turnaround_run": run, "version": f"rigged/{file}", "bytes": len(data)}
    if ctx.step is not None:
        ctx.step("Import")
    ctx.progress("imported into the library", 1.0)
    return [{"kind": "mesh", "path": str(target), "prompt": str(parent.get("prompt") or ""),
             "params": {"action": "autorig", "run": run, "file": file,
                        "name": (parent.get("params") or {}).get("name"),
                        "humanoid": params.get("humanoid"),
                        "inputs": list(params.get("inputs") or [])},
             "meta": meta, "tags": ["rigged"]}]


def rig_markers(ctx, params):
    """The user's eight points become the rig: the app builds the skeleton from them (its /api/rig-markers,
    which also rebuilds the rigged GLB synchronously), and the rigged model lands under the model it came
    from, exactly as an autorig's does."""
    run, file = str(params.get("run") or ""), str(params.get("file") or "")
    markers = params.get("markers") or {}
    parent = ctx.db.get_asset((params.get("inputs") or [""])[0]) or {}
    if ctx.step is not None:
        ctx.step("Send markers")
    ctx.progress("sending the eight points to the turnaround app", 0.1)
    post_json(ctx, "/api/rig-markers", {"run": run, "file": file, "markers": markers}, timeout=900)
    if ctx.step is not None:
        ctx.step("Build rig")
    ctx.progress("the app is building the rig from your points", 0.4)
    data = get_bytes(ctx, f"/api/rigged/{quote(run)}/{quote(file)}", timeout=900)
    target = Path(ctx.job_dir) / f"rigged-{Path(file).name}"
    target.write_bytes(data)
    meta = {**(parent.get("meta") or {}), "label": "Rigged + animations", "rigged": True, "animated": True,
            "turnaround_run": run, "version": f"rigged/{file}", "bytes": len(data)}
    if ctx.step is not None:
        ctx.step("Import")
    ctx.progress("imported into the library", 1.0)
    return [{"kind": "mesh", "path": str(target), "prompt": str(parent.get("prompt") or ""),
             "params": {"action": "rig_markers", "run": run, "file": file, "markers": markers,
                        "name": (parent.get("params") or {}).get("name"),
                        "humanoid": params.get("humanoid"), "inputs": list(params.get("inputs") or [])},
             "meta": meta, "tags": ["rigged"]}]


def front_view(ctx, asset):
    """The app's orthographic front render of a model, with the marker geometry (bounds, the pixel↔model
    mapping, and its suggested points): the stepper's Place points page draws its pins with it. The PNG
    travels as a data URL — the page draws pins on a canvas, it never needs the app's address."""
    meta = asset.get("meta") or {}
    run, file = str(meta.get("turnaround_run") or ""), model_file(asset)
    if not run or not file.endswith(".glb"):
        raise UserError("This model has no turnaround run behind it (import it first).")
    info = get_json(ctx, f"/api/front-view/{quote(run)}/{quote(file)}?json=1", timeout=300)
    png = get_bytes(ctx, f"/api/front-view/{quote(run)}/{quote(file)}", timeout=300)
    return {"run": run, "file": file, "info": info,
            "png": "data:image/png;base64," + base64.b64encode(png).decode("ascii")}


def run(job, ctx):
    """One character job: analyze the sheet, queue the run, follow it, and import its GLBs as mesh assets.
    A run that reaches the A-pose review pauses the job for the user; the continuation pass (params.reviewed)
    starts where the pause left off: post the user's answer, follow the run, import its GLBs.
    autorig, rig_markers and export_clips are the app's rigging, run on a model this library already has."""
    with ctx.residency.exclusive(f"characters: {job.get('action') or 'from_sheet'}"):
        return _run(job, ctx)


def _run(job, ctx):
    params = dict(job.get("params") or {})
    action = str(job.get("action") or "from_sheet")
    if action == "export_clips":
        return export_clips(ctx, params)
    if action == "autorig":
        return autorig(ctx, params)
    if action == "rig_markers":
        return rig_markers(ctx, params)
    if action == "analyze":
        return analyze_picture(ctx, params)
    if action == "redraw":
        return redraw_picture(ctx, job, params)
    inputs = list(params.get("inputs") or [])
    asset = ctx.db.get_asset(inputs[0] if inputs else "")
    if asset is None or not Path(str(asset["path"])).is_file():
        raise UserError("The sheet this job was made from is gone. Pick it again.")
    service(ctx)  # the manifest already proved it answers; say so plainly if it went away since
    if params.get("reviewed"):  # the continuation pass: the pose review has been answered
        run_name = str(params.get("run_name") or "")
        if not run_name:
            raise UserError("This job lost the turnaround run it was reviewing.")
        if ctx.step is not None:
            ctx.step("Answer review")
        ctx.progress("answering the pose review", 0.2)
        if str(find_run(ctx, run_name).get("status") or "") == "review":
            choice = str((job.get("meta") or {}).get("review_choice", {}).get("action") or "approve")
            answer = {"run": run_name, "action": choice}
            if choice == "redo":  # redraw the whole four-view pose picture, with any kept details
                answer["targets"] = ["four"]
                answer["keep"] = params.get("keep") or ""
            post_json(ctx, "/api/pose", answer)
            ctx.log(f"posted the pose review: {choice}")
        result = await_run(ctx, job, run_name, params)
        return import_glbs(ctx, job, run_name, result, params)
    if ctx.step is not None:
        ctx.step("Send sheet")
    ctx.progress("sending the sheet", 0.0)
    data = Path(str(asset["path"])).read_bytes()
    analysis = post_bytes(ctx, "/api/analyze", data)
    upload_id = str(analysis.get("id") or "")
    if not upload_id:
        raise UserError("The turnaround app didn't accept the sheet.")
    labels = default_labels(analysis)
    pose = params.get("pose") or "apose"
    if pose == "drawn" and sum(label != "skip" for label in labels.values()) < 2:
        # one picture as drawn: the turnaround app builds it with Pixal3D straight from the picture, no A-pose redraw
        ctx.log("one view, as drawn: Pixal3D builds the model straight from the picture (no A-pose redraw)")
    body = {"id": upload_id, "labels": labels, "pose": pose,
            "engine": params.get("engine") or "auto", "styles": params.get("styles") or ["hybrid"],
            "name": params.get("name") or "", "texture": params.get("texture") or "native",
            "rig": bool(params.get("rig"))}   # rigging is optional: the Rig step (autorig) does it when asked
    if params.get("keep"):
        body["keep"] = params["keep"]
    if params.get("posed"):   # a wizard picture already stands in A-pose: the hands may be replaced, nothing is re-posed
        body["posed"] = True
    if params.get("view"):    # "threequarter": drawn as a ¾ view, at the turn the wizard asked for (the app turns the model back)
        body["view"] = params["view"]
        if params.get("view_yaw") is not None:
            body["view_yaw"] = params["view_yaw"]
    if pose in APOSES or params.get("posed"):  # replace the drawn hands with modelled ones (None keeps the drawing's hands)
        body["hands"] = params.get("hands")
    if ctx.step is not None:
        ctx.step("Queue run")
    stop_if_cancelled(ctx, job)  # last moment before a run exists on the turnaround app
    ctx.progress("queued in the turnaround app", 0.1)
    run_name = str(post_json(ctx, "/api/generate", body).get("run") or "")
    if not run_name:
        raise UserError("The turnaround app didn't start a run.")
    ctx.log(f"turnaround run: {run_name}")
    result = await_run(ctx, job, run_name, params)
    return import_glbs(ctx, job, run_name, result, params)
