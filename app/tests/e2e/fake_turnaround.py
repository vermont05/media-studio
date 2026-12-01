#!/usr/bin/python3 -I
"""The fake turnaround service: the characters module's borrowed app, faked in stdlib + PIL.

Implements the API contract of /home/vermont/Hunyuan3D-2/turnaround/app/server.py, validation included
("Mark at least two views." and the rest, verbatim), with runs that walk the real stage sequence in ~10 s:
pose -> (A-pose: review) -> shape -> paint_* -> hands -> rig -> done, writing real view PNGs and real GLBs.
analyze() answers 1 figure for a small sheet and 4 for a big one (the figures a sheet shows by its size).
POST /api/redraw (the studio wizard's pose-only run) answers a run that only "draws": ~2 s, done, with its canvas
(pose/four.png for the four-view target) or its cut-out (views/front.png), and no review gate.

Rigging: GET /api/rigged/<run>/<file> answers one real rigged GLB (the --rigged fixture: the real app's
own built file, with a skeleton, skins and four animation clips), and POST /api/export-clips answers the
same file as the baked model, so the studio's rig path, the Animate view and the clip export run for real
against a rigged model that exists. POST /api/import-mesh gives an uploaded GLB a run of its own
(the <name>-import run, listed and rigged like any other), which is what the studio does to rig a model it
did not generate. GET /mixamo-clips/* reads the real private clip folder read-only
(index.json plus each clip's .json/.png), optionally capped to its first N clips.
The marker rig (T19): POST /api/rig-markers takes the user's eight points and builds the rig from them
(the same rigged fixture, materialized synchronously), and GET /api/front-view/<run>/<file> answers a
front PNG — with ?json=1, the marker geometry instead: bounds, the pixel↔model mapping
(x = x0 + px·scale, y = y1 − py·scale) and the suggested points.

Run:  python3 fake_turnaround.py --port <port> --work <dir> [--slow]
Extras for the e2e tests (not part of the real app): POST /test/kill-runs {"fail": true} makes every
current/future run fail, so a click-through test can produce a failed job and try the Retry button.
POST /test/analyze-fail {"times": N, "error": "..."} makes the next N POST /api/analyze calls fail with
that message (the studio's own read of the picture keeps working), and --analyze-delay SECONDS makes
every picture read take that long, so a test can catch the page while the analysis is still running.
POST /test/qa {"mode": "full" | "warning" | "none"} says what the runs report from the model quality stage
(model_qa.py): a full report, the rig stage's soft checks failing (warnings the studio shows as ⚠), or no
report at all — the shapes are the real stage's, field for field.
"""
import argparse
import hashlib
import json
import re
import shutil
import socketserver
import subprocess
import threading
import time
import uuid
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

VIEW_NAMES = ("front", "left", "back", "right")
VIEW_ORDER = ("front", "right", "back", "left")
LABELS = ("front", "left", "back", "right", "skip")
POSES = ("drawn", "apose", "apose_view")
POSE_TARGETS = ("frontback", "left", "right", "four")
REDRAW_TARGETS = ("apose_view", "apose_four", "threequarter")   # POST /api/redraw: the wizard's pose-only runs
REDRAW_LAYOUT = {"apose_view": "view", "apose_four": "four", "threequarter": "threequarter"}
THREEQUARTER_YAW = 40.0
ENGINES = ("auto", "pixal3d", "multiview")
STYLES = ("hybrid", "inferred", "projection")
STYLE_FILE = {"hybrid": "textured_hybrid.glb", "inferred": "textured_inferred.glb",
              "projection": "textured.glb", "pbr": "textured_pbr.glb"}
VERSION_LABELS = {"hybrid": "Hybrid", "inferred": "Inferred", "projection": "Projection", "pbr": "PBR"}
MAX_UPLOAD = 40 * 1024 * 1024
MAX_MESH = 200 * 1024 * 1024          # POST /api/import-mesh: a model for rigging, not a sheet
IMPORT_FILE = "imported.glb"          # the finished-model file an imported run holds
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CLIP_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_EXPORT = 50
HERE = Path(__file__).resolve().parent
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"
BIG_SHEET = 1200          # a sheet at least this wide is read as a four-view sheet
RIGGED_FIXTURE = "/home/vermont/Hunyuan3D-2/turnaround/out/sheet-20261111-113702/rigged/textured_pbr.glb"
MIXAMO_DIR = "/home/vermont/src/mixamo-clips"   # private clips, read-only: this service never writes there

STATE = {"work": Path("."), "out": Path("."), "runs": {}, "order": [], "lock": threading.Lock(),
         "fail_runs": False, "mixamo": Path(MIXAMO_DIR), "mixamo_limit": 0, "rigged": Path(RIGGED_FIXTURE),
         "clip_index": None,
         "analyze_delay": 0.0,                          # --analyze-delay: every picture read takes this long
         "analyze_fail": {"times": 0, "error": ""},     # POST /test/analyze-fail: fail the next N reads
         "qa": "full"}                                  # POST /test/qa {"mode"}: what the runs report from model_qa


class UserError(Exception):
    pass


def log(text):
    print(f"[fake-turnaround] {text}", flush=True)


# ---------------------------------------------------------------- the fake workers

def make_png(path, tone, size=(160, 240)):
    from PIL import Image, ImageDraw
    image = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(image)
    draw.ellipse([size[0] * 0.25, size[1] * 0.05, size[0] * 0.75, size[1] * 0.3], fill=(tone, 90, 110))
    draw.rectangle([size[0] * 0.35, size[1] * 0.3, size[0] * 0.65, size[1] * 0.75], fill=(tone, 120, 150))
    image.save(path)


def make_glb(path, tone):
    answer = subprocess.run([HY_PYTHON, str(HERE / "fake_workers" / "make_glb.py"), str(path), str(tone)],
                            capture_output=True, text=True, timeout=120)
    if answer.returncode != 0 or not Path(path).is_file():
        raise RuntimeError(f"fake glb failed: {answer.stderr[-200:]}")


def sleep_ticks(seconds, run):
    left = seconds
    while left > 0:
        if run.get("killed"):
            return False
        time.sleep(min(0.1, left))
        left -= 0.1
    return True


def process(run):
    """One run's thread: the stage sequence the real app walks, in fast-forward (~10 s)."""
    name, meta = run["name"], run["meta"]
    try:
        while True:
            meta["status"], meta["stage"] = "running", "pose"
            if not sleep_ticks(2.0, run):
                raise RuntimeError("the fake turnaround service stopped (test switch)")
            run_views(meta)
            if meta.get("pose_only"):   # /api/redraw: the redrawn picture is the whole result, and the wizard reviews it
                break
            if meta["pose"] in ("apose", "apose_view"):
                meta["status"], meta["stage"] = "review", None
                while not meta.get("pose_approved"):
                    if run.get("killed"):
                        raise RuntimeError("the fake turnaround service stopped (test switch)")
                    time.sleep(0.15)
                meta["pose_approved"] = False
                if meta.get("pose_redo"):
                    meta["pose_redo"] = False
                    continue                     # redraw the four-view pose, then review again
            break
        if meta.get("pose_only"):   # a redraw's answer is its picture: no shape, no paint, no rig, no review gate
            meta["status"], meta["stage"] = "done", None
            meta["seconds"]["total"] = round(time.time() - meta["created"], 2)
            log(f"run {name}: redraw done ({len(meta['references'])} view(s) drawn, {meta['layout']})")
            return
        meta["status"], meta["stage"] = "running", "shape"
        sleep_ticks(2.0, run)
        for style in meta["styles"]:
            meta["stage"] = f"paint_{style}"
            sleep_ticks(1.5, run)
            make_glb(meta["dir"] / STYLE_FILE[style], 60 + len(meta["versions"]) * 70)
            meta["versions"].append({"file": STYLE_FILE[style], "label": VERSION_LABELS[style]})
        if meta["pose"] in ("apose", "apose_view"):
            meta["stage"] = "hands"
            sleep_ticks(0.6, run)
        meta["stage"] = "rig"
        sleep_ticks(1.0, run)
        meta["status"], meta["stage"] = "done", None
        meta["seconds"]["total"] = round(time.time() - meta["created"], 2)
        log(f"run {name}: done ({len(meta['versions'])} model(s))")
    except Exception as error:  # the real app's "failed" outcome
        if run.get("cancelled"):     # /api/cancel stopped it: stays "cancelled", like the app
            log(f"run {name}: cancelled")
            return
        meta["status"], meta["stage"] = "failed", None
        meta["error"] = str(error)[:300]
        log(f"run {name}: failed: {meta['error']}")


# ---------------------------------------------------------------- the API pieces

def analyze(data):
    if not data:
        raise UserError("No image was received.")
    gate = STATE["analyze_fail"]            # test switch: the page's own autodetect read fails N times
    if gate["times"] > 0:
        gate["times"] -= 1
        raise UserError(gate["error"] or "The picture could not be read (test switch).")
    if STATE["analyze_delay"]:              # test switch: a slow read, so the page shows it running
        time.sleep(STATE["analyze_delay"])
    from PIL import Image
    import io
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        raise UserError("That file could not be read as an image.")
    upload_id = uuid.uuid4().hex
    folder = STATE["work"] / upload_id
    folder.mkdir(parents=True, exist_ok=True)
    sheet = folder / "sheet.png"
    image.convert("RGB").save(sheet)
    big = image.width >= BIG_SHEET
    labels = ["front", "left", "back", "right"] if big else ["front"]
    figures = []
    for index, label in enumerate(labels):
        file = f"figure_{index}.png"
        make_png(folder / file, 40 + index * 45, size=(120, 200))
        figures.append({"file": file, "url": f"work/{upload_id}/{file}", "label": label})
    (folder / "analysis.json").write_text(json.dumps({"figures": figures}))
    return {"id": upload_id, "sheet": f"work/{upload_id}/sheet.png", "figures": figures}


def run_views(meta):
    """The pictures one fake run leaves in its folder: a pose-only redraw's canvas (pose/four.png) and cut-outs
    (views/*.png), then a 3D run's views. Sizes match what the real steps write, so the review frame reads them right."""
    views = meta["dir"] / "views"
    views.mkdir(parents=True, exist_ok=True)
    if meta.get("layout") == "four":
        (meta["dir"] / "pose").mkdir(parents=True, exist_ok=True)
        make_png(meta["dir"] / "pose" / "four.png", 70, size=(1792, 1024))   # 640+384+640+384 slots, 1024 tall
        names = list(VIEW_ORDER)
    else:
        names = ["front"]
    for index, view in enumerate(names):
        if view in meta["references"]:
            make_png(views / f"{view}.png", 40 + index * 45, size=(740, 1100))  # real A-pose views are ~740x880: taller than the review frame


def unique_run_name(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:48]
    base = slug or time.strftime("sheet-%Y%m%d-%H%M%S")
    name, n = base, 1
    with STATE["lock"]:
        while name in STATE["runs"]:
            n += 1
            name = f"{base}-{n}"
    return name


def generate(body):
    engine = str(body.get("engine") or "auto")
    if engine not in ENGINES:
        raise UserError("That 3D method isn't known.")
    upload_id = str(body.get("id") or "")
    folder = STATE["work"] / upload_id
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
        raise UserError("That upload has expired. Paste the image again.")
    labels = body.get("labels")
    if not isinstance(labels, dict):
        raise UserError("The view labels are missing.")
    analysis = json.loads((folder / "analysis.json").read_text())
    files = [item["file"] for item in analysis["figures"]]
    if set(labels) != set(files) or any(value not in LABELS for value in labels.values()):
        raise UserError("The view labels don't match this image. Paste the image again.")
    chosen = {label: file for file, label in labels.items() if label != "skip"}
    if len(set(chosen)) < len(chosen):
        raise UserError("Each view can be used only once. Set the extra one to Skip.")
    if "front" not in chosen:
        raise UserError("Mark one figure as Front. The texture needs it.")
    pose = str(body.get("pose") or "apose")
    if pose not in POSES:
        raise UserError("That pose option isn't known.")
    styles = body.get("styles") or ["hybrid"]
    if engine == "multiview" and (not isinstance(styles, list) or not styles
                                  or any(style not in STYLES for style in styles)):
        raise UserError("Choose at least one texture style.")
    if engine == "auto":
        engine = "pixal3d" if len(chosen) == 1 else "multiview"
    if pose == "drawn" and len(chosen) == 1:   # mirrors the real app: one picture as drawn -> Pixal3D, no redraw
        engine = "pixal3d"
    if pose == "apose_view":   # mirrors the real app: one picture in its own perspective -> Pixal3D
        engine = "pixal3d"
    posed = bool(body.get("posed"))   # a wizard picture already in A-pose: nothing is re-posed, the hands are allowed
    view = str(body.get("view") or "")
    try:
        view_yaw = None if body.get("view_yaw") is None else float(body["view_yaw"])
    except (TypeError, ValueError):
        raise UserError("The picture's turn isn't a number.")
    three_quarter = pose == "drawn" and view == "threequarter"   # mirrors the real app: a ¾ picture is the single-picture route
    if three_quarter:
        engine = "pixal3d"
    if engine == "pixal3d":
        styles = ["pbr"]
    styles = [style for style in STYLES if style in styles] or (["pbr"] if engine == "pixal3d" else ["hybrid"])

    name = unique_run_name(body.get("name"))
    directory = STATE["out"] / name
    directory.mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "status": "queued", "stage": None, "error": None, "created": time.time(),
            "seconds": {}, "pose": pose, "keep": str(body.get("keep") or "")[:500], "pose_only": False,
            "pose_targets": ["four"] if pose in ("apose", "apose_view") else [], "seed": 42,
            "hands": None, "engine": engine,
            "layout": "view" if (pose == "apose_view" or three_quarter) else "front" if engine == "pixal3d" else "four",
            "posed": posed, "view": view or None, "view_yaw": view_yaw if three_quarter else None,
            "styles": styles, "text": str(body.get("text") or ""), "notes": [], "versions": [],
            "references": [label for label in VIEW_ORDER if label in chosen], "dir": directory,
            "pose_approved": False, "pose_redo": False}
    run = {"name": name, "meta": meta}
    with STATE["lock"]:
        if STATE["fail_runs"]:
            meta["status"], meta["stage"] = "failed", None
            meta["error"] = "the fake turnaround service is down (test switch)"
            return {"run": name}
        STATE["runs"][name] = run
        STATE["order"].append(name)
    import shutil
    shutil.rmtree(folder, ignore_errors=True)   # the real generate() deletes the upload folder
    threading.Thread(target=process, args=(run,), daemon=True, name=f"run-{name}").start()
    log(f"run {name}: queued (pose={pose}, engine={engine}, styles={styles})")
    return {"run": name}


def redraw(body):
    """POST /api/redraw (the studio wizard's pose-only run), validated the way the real app's route validates it:
    a live upload, the labels for its figures, a known target, one Front, and the keep-the-angle target taking one
    picture. The run only "draws": it ends done with its canvas / cut-outs, and no review gate."""
    upload_id = str(body.get("id") or "")
    folder = STATE["work"] / upload_id
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
        raise UserError("That upload has expired. Paste the image again.")
    target = str(body.get("target") or "")
    if target not in REDRAW_TARGETS:
        raise UserError("That redraw option isn't known.")
    labels = body.get("labels")
    if not isinstance(labels, dict):
        raise UserError("The view labels are missing.")
    analysis = json.loads((folder / "analysis.json").read_text())
    files = [item["file"] for item in analysis["figures"]]
    if set(labels) != set(files) or any(value not in LABELS for value in labels.values()):
        raise UserError("The view labels don't match this image. Paste the image again.")
    chosen = {label: file for file, label in labels.items() if label != "skip"}
    if len(set(chosen)) < len(chosen):
        raise UserError("Each view can be used only once. Set the extra one to Skip.")
    if "front" not in chosen:
        raise UserError("Mark one figure as Front. The redraw needs it.")
    if target == "apose_view" and len(chosen) > 1:
        raise UserError("Keeping the picture's own angle redraws one picture, not a sheet. Choose the four-view sheet.")
    name = unique_run_name(body.get("name") or f"redraw-{target}")
    directory = STATE["out"] / name
    directory.mkdir(parents=True, exist_ok=True)
    layout = REDRAW_LAYOUT[target]
    meta = {"name": name, "status": "queued", "stage": None, "error": None, "created": time.time(), "seconds": {},
            "pose": "apose", "pose_only": True, "redraw_target": target, "keep": str(body.get("keep") or "")[:500],
            "pose_targets": ["four"], "seed": 1234, "hands": None, "engine": "pixal3d" if layout != "four" else "multiview",
            "layout": layout, "posed": True, "view": "threequarter" if target == "threequarter" else None,
            "view_yaw": THREEQUARTER_YAW if target == "threequarter" else None, "styles": [], "text": "",
            "notes": [], "versions": [], "references": [label for label in VIEW_ORDER if label in chosen],
            "dir": directory, "pose_approved": True, "pose_redo": False}
    run = {"name": name, "meta": meta}
    with STATE["lock"]:
        if STATE["fail_runs"]:
            meta["status"], meta["stage"] = "failed", None
            meta["error"] = "the fake turnaround service is down (test switch)"
            return {"run": name}
        STATE["runs"][name] = run
        STATE["order"].append(name)
    shutil.rmtree(folder, ignore_errors=True)
    threading.Thread(target=process, args=(run,), daemon=True, name=f"run-{name}").start()
    log(f"run {name}: redraw queued (target={target}, layout={layout})")
    return {"run": name, "target": target, "layout": layout,
            "view_yaw": THREEQUARTER_YAW if target == "threequarter" else None}


def cancel_run(body):
    """Like the app's /api/cancel: queued/review runs are cancelled at once, a running one stops."""
    name = str(body.get("run") or "")
    run = STATE["runs"].get(name)
    if run is None:
        raise UserError("That run no longer exists.")
    meta = run["meta"]
    if meta["status"] not in ("queued", "running", "review"):
        raise UserError("That run has already finished.")
    meta["status"], meta["stage"], meta["error"] = "cancelled", None, "Cancelled."
    run["cancelled"] = run["killed"] = True   # its thread stops at the next tick
    STATE.setdefault("cancelled", []).append(name)
    return {"run": name, "status": "cancelled"}


def review_pose(body):
    name = str(body.get("run") or "")
    run = STATE["runs"].get(name)
    if run is None:
        raise UserError("That run no longer exists.")
    meta = run["meta"]
    if meta["status"] != "review":
        raise UserError("That run isn't waiting for review.")
    action = str(body.get("action") or "")
    if action == "redo":
        targets = body.get("targets") or ["four"]
        if not isinstance(targets, list) or not targets or any(item not in POSE_TARGETS for item in targets):
            raise UserError("Choose at least one view to redraw.")
        meta["pose_redo"] = True
        meta["seed"] = 1234
    elif action != "approve":
        raise UserError("That action isn't known.")
    meta["pose_approved"] = True
    meta["status"] = "queued"
    log(f"run {name}: pose {action}")
    return {"run": name}


def import_mesh(data, filename, name, turn):
    """An uploaded GLB becomes a finished run: the fake validates it the way the app does (a .glb, the glTF
    magic, one of the four turns), normalises it with the same trimesh steps the app runs (its own python has
    trimesh, this fake's does not, so the model is filed as it arrived), and lists it like any other run."""
    if len(data) > MAX_MESH:
        raise UserError(f"That model is larger than {MAX_MESH // 2**20} MB.")
    if data[:4] != b"glTF":
        raise UserError("Import a .glb model (a glTF binary).")
    if turn not in (0, 90, 180, 270):
        raise UserError("Turn the model by 0, 90, 180, or 270 degrees.")
    name = unique_run_name(f"{(name or Path(filename).stem)}-import")
    directory = STATE["out"] / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / IMPORT_FILE).write_bytes(data)
    meta = {"name": name, "status": "done", "stage": None, "error": None, "created": time.time(),
            "seconds": {}, "pose": "drawn", "keep": "", "pose_targets": [], "seed": 42, "hands": None,
            "engine": "import", "layout": "split", "styles": [], "text": "", "notes": [], "source": "import",
            "turn": turn, "versions": [{"file": IMPORT_FILE, "label": "Uploaded model"}], "references": [],
            "dir": directory, "pose_approved": True, "pose_redo": False}
    run = {"name": name, "meta": meta}
    with STATE["lock"]:
        if STATE["fail_runs"]:
            meta["status"], meta["stage"] = "failed", None
            meta["error"] = "the fake turnaround service is down (test switch)"
            return {"run": name}
        STATE["runs"][name] = run
        STATE["order"].append(name)
    log(f"run {name}: imported {filename} (turn {turn}, {len(data)} bytes)")
    return {"run": name, "file": IMPORT_FILE}


def qa_report(meta, mode):
    """The model quality stage's report (the real app's model_qa.py: its automatic fixes, then its checks,
    one section per stage) keyed by model file, exactly as GET /api/runs reports it — so the studio's
    quality line reads the same here as on a real box.
    mode "full": every check passes, with the fixes on record;
         "warning": the rig stage's two soft checks fail (a rigged model left facing off the front, feet
         not level) — the page shows ⚠ with their details;
         "none": the stage wrote nothing for this run (an app that has no quality stage).
    A hard failure is never reported: it fails the build, so the run never finishes (see POST /test/kill-runs)."""
    if mode == "none":
        return {}
    rigged = set(meta.get("rigged_files") or ())
    reports = {}
    for item in meta["versions"]:
        file = item["file"]
        if not file.endswith(".glb"):
            continue
        checks = [{"name": "whole", "ok": True, "detail": "0 holes, 0 open edges", "hard": True},
                  {"name": "no floaters", "ok": True, "detail": "0 floating fragments", "hard": True},
                  {"name": "normals", "ok": True, "detail": "normals in the file", "hard": True},
                  {"name": "pieces", "ok": True, "detail": "1 pieces (small parts touching the body are kept)", "hard": False}]
        report = {"build": {"fixed": ["dropped 2 floating fragments (214 triangles)", "added normals"],
                            "checks": checks, "shape": {"pieces": 1, "holes": 0, "open_edges": 0},
                            "ok": True, "warnings": []}}
        if file in rigged:
            rig_checks = [{"name": "whole after rigging", "ok": True,
                           "detail": "0 new holes, 0 pieces split off", "hard": True}]
            if mode == "warning":
                rig_checks += [{"name": "facing the front", "ok": False, "detail": "turned +13.5 degrees", "hard": False},
                               {"name": "feet level", "ok": False, "detail": "soles 1.20% of the height apart", "hard": False}]
            else:
                rig_checks += [{"name": "facing the front", "ok": True, "detail": "turned +1.2 degrees", "hard": False},
                               {"name": "feet level", "ok": True, "detail": "soles 0.10% of the height apart", "hard": False}]
            report["rig"] = {"fixed": [], "checks": rig_checks, "shape": {"pieces": 1, "holes": 0, "open_edges": 0},
                             "ok": True,
                             "warnings": [f"{c['name']}: {c['detail']}" for c in rig_checks if not c["ok"]]}
        reports[file] = report
    return reports


def describe_run(run):
    meta = run["meta"]
    directory = meta["dir"]
    views = [{"name": view, "url": f"runs/{meta['name']}/views/{view}.png", "score": 0.9, "mirrored": False}
             for view in VIEW_ORDER if (directory / "views" / f"{view}.png").is_file()]
    versions = [{"file": item["file"], "label": item["label"], "url": f"runs/{meta['name']}/{item['file']}",
                 "bytes": (directory / item["file"]).stat().st_size if (directory / item["file"]).is_file() else 0}
                for item in meta["versions"]]
    return {"name": meta["name"], "status": meta["status"], "stage": meta["stage"], "error": meta["error"],
            "created": meta["created"], "seconds": meta["seconds"], "pose": meta["pose"], "keep": meta["keep"],
            "versions": versions, "views": views, "hands": meta["hands"], "layout": meta["layout"],
            "drift": None, "engine": meta["engine"], "text": meta["text"], "notes": meta["notes"],
            "pose_only": bool(meta.get("pose_only")), "redraw_target": meta.get("redraw_target"),
            "posed": bool(meta.get("posed")), "view": meta.get("view"), "view_yaw": meta.get("view_yaw"),
            "turn": int(meta.get("turn") or 0),   # how far an imported model was turned at import (the no-double-turn test reads this)
            "qa": qa_report(meta, STATE["qa"]),   # the model quality stage's report, one per model file
            "sheet": f"runs/{meta['name']}/sheet.png"}


# ---------------------------------------------------------------- rigging and the Mixamo library

def clip_index():
    """The library index: the real clip folder's index.json, capped to its first N clips that have both
    their .json and .png (the fake only ever serves files the folder really has)."""
    if STATE["clip_index"] is not None:
        return STATE["clip_index"]
    folder, entries = STATE["mixamo"], []
    try:
        raw = json.loads((folder / "index.json").read_text())
    except (OSError, ValueError):
        raw = []
    for item in raw:
        if not isinstance(item, dict) or not CLIP_ID.match(str(item.get("id") or "")):
            continue
        if not ((folder / f"{item['id']}.json").is_file() and (folder / f"{item['id']}.png").is_file()):
            continue
        entries.append(item)
        if STATE["mixamo_limit"] and len(entries) >= STATE["mixamo_limit"]:
            break
    STATE["clip_index"] = entries
    log(f"mixamo library: {len(entries)} clips from {folder}")
    return entries


def serve_clip(name):
    """One library file by exact name: the index, or a 32-hex clip id's .json/.png. Read-only, validated."""
    folder = STATE["mixamo"]
    if name == "index.json":
        return json.dumps(clip_index()).encode(), "application/json"
    if CLIP_ID.match(Path(name).stem) and Path(name).suffix.lower() in (".json", ".png"):
        target = folder / name
        if not target.is_file():
            return None, None
        kind = "application/json" if Path(name).suffix.lower() == ".json" else "image/png"
        return target.read_bytes(), kind
    return None, None


def rigged_glb(run, file):
    """The run's rigged model with its starter animations: the real app builds this in about a minute;
    here it is the rigged fixture, copied into the run's folder so its address reads like the app's."""
    model = STATE["out"] / run / file
    if run not in STATE["runs"] or not file.endswith(".glb") or not model.is_file():
        raise UserError("That model no longer exists.")
    target = STATE["out"] / run / "rigged" / file
    if not target.is_file():
        if not STATE["rigged"].is_file():
            raise UserError("The rig exporter isn't installed on this machine.")
        target.parent.mkdir(parents=True, exist_ok=True)
        sleep_ticks(5.0, STATE["runs"][run])   # the first build takes a moment, like the real app's minute
        shutil.copyfile(STATE["rigged"], target)
    # the rig stage ran on this model, so its report has a rig section (the studio reads it for rigged assets)
    STATE["runs"][run]["meta"].setdefault("rigged_files", set()).add(file)
    return target


def turn_model(body):
    """POST /api/turn-model: the run's model turns about the vertical axis (the studio's Turn buttons ask for
    this on an imported run), and its rig — built facing the old way — moves to a rig-old-<time>/ folder, as
    the real app's route does. meta.turn adds the turn up; the model file itself is turned by the studio's
    own turn script (the same trimesh steps the real app runs)."""
    run, file = str(body.get("run", "")), str(body.get("file", ""))
    try:
        degrees = int(body.get("degrees", 0)) % 360
    except (TypeError, ValueError):
        raise UserError("Turn by 90, 180, or 270 degrees.")
    if degrees not in (90, 180, 270):
        raise UserError("Turn by 90, 180, or 270 degrees.")
    with STATE["lock"]:
        runrow = STATE["runs"].get(run)
        if runrow is None:
            raise UserError("That run no longer exists.")
        model = STATE["out"] / run / file
        if not file.endswith(".glb") or not model.is_file():
            raise UserError("That model no longer exists.")
        stash = STATE["out"] / run / f"rig-old-{time.strftime('%Y%m%d-%H%M%S')}"
        for old in (STATE["out"] / run / "rigged",):   # the rigged copies face the old way: set them aside
            if old.exists():
                stash.mkdir(exist_ok=True)
                shutil.move(str(old), str(stash / old.name))
        answer = subprocess.run([HY_PYTHON, str(HERE.parents[2] / "engines" / "hunyuan3d" / "workers" / "turn_glb.py"), str(model), str(degrees)],
                                capture_output=True, text=True, timeout=180)
        if answer.returncode != 0:
            raise UserError(f"the model couldn't be turned: {(answer.stderr or answer.stdout).strip()[:200]}")
        runrow["meta"]["turn"] = (int(runrow["meta"].get("turn") or 0) + degrees) % 360
    log(f"run {run}: turned {file} {degrees} degrees (its rig set aside)")
    return {"run": run, "file": file, "turned": degrees}


def export_clips(body):
    """The rigged model with library clips baked in: the same answer shape as the real app's export route."""
    run, file, clips = str(body.get("run", "")), str(body.get("file", "")), body.get("clips")
    if not isinstance(clips, list) or not 1 <= len(clips) <= MAX_EXPORT \
            or not all(isinstance(item, str) and CLIP_ID.fullmatch(item)
                       and (STATE["mixamo"] / f"{item}.json").is_file() for item in clips):
        raise UserError(f"Choose between 1 and {MAX_EXPORT} library clips.")
    rigged = rigged_glb(run, file)
    ids = sorted(set(clips))
    name = f"{Path(file).stem}-{hashlib.sha256(','.join(ids).encode()).hexdigest()[:10]}.glb"
    target = rigged.parent / name
    if not target.is_file():
        if not STATE["rigged"].is_file():
            raise UserError("The rig exporter isn't installed on this machine.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(STATE["rigged"], target)
    log(f"run {run}: exported {len(ids)} clips -> rigged/{name}")
    return {"url": f"runs/{run}/rigged/{name}"}


MARKER_KEYS = ("chin", "groin", "LeftElbow", "RightElbow", "LeftWrist", "RightWrist", "LeftKnee", "RightKnee")
FRONT = {"width": 320, "height": 420, "x0": -1.6, "y1": 2.1, "scale": 0.01}
FRONT_SUGGEST = {"chin": [0.0, 1.75], "groin": [0.0, 0.95],
                 "LeftElbow": [0.35, 1.25], "RightElbow": [-0.35, 1.25],
                 "LeftWrist": [0.45, 1.0], "RightWrist": [-0.45, 1.0],
                 "LeftKnee": [0.12, 0.5], "RightKnee": [-0.12, 0.5]}


def front_view(run, file, want_json):
    """GET /api/front-view/<run>/<file>: the front render plus the marker geometry the app's marker page
    draws pins with — the bounds, the pixel↔model mapping (x = x0 + px·scale, y = y1 − py·scale) and its
    suggested points, the same shape the real route answers. ?json=1 asks for the geometry alone."""
    with STATE["lock"]:
        runrow = STATE["runs"].get(run)
        model = STATE["out"] / run / file
        if runrow is None or not file.endswith(".glb") or not model.is_file():
            raise UserError("That model no longer exists.")
        png = STATE["out"] / run / "front-view.png"
        if not png.is_file():
            make_png(png, 90, size=(FRONT["width"], FRONT["height"]))
    if want_json:
        info = {"width": FRONT["width"], "height": FRONT["height"], "x0": FRONT["x0"], "y1": FRONT["y1"],
                "scale": FRONT["scale"],
                "bounds": {"min_x": -1.5, "max_x": 1.5, "min_y": 0.0, "max_y": 2.0},
                "suggest": dict(FRONT_SUGGEST)}
        return info
    return png.read_bytes()


def rig_markers(body):
    """POST /api/rig-markers: the user's eight marker points. The fake builds the rig synchronously by
    materializing the rigged fixture (which GET /api/rigged then serves), like the real route does."""
    run, file, markers = str(body.get("run", "")), str(body.get("file", "")), body.get("markers")
    if not isinstance(markers, dict) or sorted(markers.keys()) != sorted(MARKER_KEYS):
        raise UserError("Send the eight marker points.")
    for value in markers.values():
        if not (isinstance(value, list) and len(value) == 2
                and all(isinstance(num, (int, float)) for num in value)):
            raise UserError("Each marker is an [x, y] pair.")
    with STATE["lock"]:
        runrow = STATE["runs"].get(run)
        model = STATE["out"] / run / file
        if runrow is None or not file.endswith(".glb") or not model.is_file():
            raise UserError("That model no longer exists.")
        runrow["meta"]["rig"] = "markers"
        runrow["meta"]["rig_version"] = time.strftime("%Y%m%d-%H%M%S")
    sleep_ticks(5.0, runrow)   # the rig from the user's points takes a moment, like the auto-rig's first build
    rigged_glb(run, file)   # build it for real, so /api/rigged answers right after
    log(f"run {run}: rig from the user's markers -> rigged/{file}")
    return {"run": run, "file": file, "rig": "markers"}


# ---------------------------------------------------------------- the HTTP shape

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def send_json(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def serve_file(self, path):
        if not path.is_file():
            return self.send_json({"error": "Not found."}, 404)
        kind = "model/gltf-binary" if path.suffix == ".glb" else "image/png"
        self.serve_bytes(path.read_bytes(), kind)

    def serve_bytes(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def safe(self, base, parts, suffixes):
        if not parts or not all(SAFE_NAME.match(part) for part in parts):
            return None
        target = base.joinpath(*parts)
        return target if target.suffix.lower() in suffixes else None

    def do_GET(self):
        parts = [part for part in self.path.split("?", 1)[0].split("/") if part]
        try:
            if not parts:
                return self.send_json({"app": "fake turnaround", "runs": len(STATE["runs"])})
            if parts == ["api", "runs"]:
                with STATE["lock"]:
                    names = sorted(STATE["order"], key=lambda n: STATE["runs"][n]["meta"]["created"], reverse=True)
                    return self.send_json({"runs": [describe_run(STATE["runs"][n]) for n in names]})
            if len(parts) == 2 and parts[0] == "mixamo-clips":   # the private clip library, read-only
                data, kind = serve_clip(parts[1])
                if data is None:
                    return self.send_json({"error": "Not found."}, 404)
                return self.serve_bytes(data, kind)
            if len(parts) == 4 and parts[:2] == ["api", "rigged"]:
                try:
                    return self.serve_file(rigged_glb(parts[2], parts[3]))
                except UserError as error:
                    return self.send_json({"error": str(error)}, 404)
            if len(parts) == 4 and parts[:2] == ["api", "front-view"]:   # GET ...?json=1 → the geometry
                answer = front_view(parts[2], parts[3], "json=1" in self.path.split("?", 1)[-1].split("&"))
                if isinstance(answer, dict):
                    return self.send_json(answer)
                return self.serve_bytes(answer, "image/png")
            if parts[0] in ("runs", "work"):
                target = self.safe(STATE["out"] if parts[0] == "runs" else STATE["work"],
                                   parts[1:], (".png", ".glb", ".json"))
                if target is None:
                    return self.send_json({"error": "Not found."}, 404)
                return self.serve_file(target)
            return self.send_json({"error": "Not found."}, 404)
        except Exception as error:
            self.send_json({"error": f"{type(error).__name__}: {error}"[:300]}, 500)

    def do_POST(self):
        parts = [part for part in self.path.split("?", 1)[0].split("/") if part]
        try:
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length)
            if parts == ["api", "analyze"]:
                if length > MAX_UPLOAD:
                    return self.send_json({"error": "That image is larger than 40 MB."}, 413)
                return self.send_json(analyze(raw))
            if parts == ["api", "import-mesh"]:
                suffix = Path(unquote(self.headers.get("X-Filename", ""))).suffix.lower()
                if suffix != ".glb":
                    return self.send_json({"error": "Import a .glb model."}, 422)
                try:
                    turn = int(self.headers.get("X-Turn", "0"))
                except ValueError:
                    turn = -1
                return self.send_json(import_mesh(raw, unquote(self.headers.get("X-Filename", "")),
                                                  unquote(self.headers.get("X-Name", "")), turn))
            body = json.loads(raw or b"{}")
            if parts == ["api", "generate"]:
                return self.send_json(generate(body))
            if parts == ["api", "redraw"]:
                return self.send_json(redraw(body))
            if parts == ["api", "cancel"]:
                return self.send_json(cancel_run(body))
            if parts == ["api", "pose"]:
                return self.send_json(review_pose(body))
            if parts == ["api", "export-clips"]:
                return self.send_json(export_clips(body))
            if parts == ["api", "turn-model"]:
                return self.send_json(turn_model(body))
            if parts == ["api", "rig-markers"]:
                return self.send_json(rig_markers(body))
            if parts == ["test", "analyze-fail"]:
                STATE["analyze_fail"] = {"times": int(body.get("times") or 1),
                                         "error": str(body.get("error") or "")}
                return self.send_json(dict(STATE["analyze_fail"]))
            if parts == ["test", "qa"]:
                mode = str(body.get("mode") or "full")
                if mode not in ("full", "warning", "none"):
                    return self.send_json({"error": "Pick full, warning or none."}, 422)
                STATE["qa"] = mode
                return self.send_json({"qa": mode})
            if parts == ["test", "kill-runs"]:
                STATE["fail_runs"] = bool(body.get("fail"))
                with STATE["lock"]:
                    for name in STATE["order"]:
                        meta = STATE["runs"][name]["meta"]
                        if STATE["fail_runs"] and meta["status"] in ("queued", "running", "review"):
                            STATE["runs"][name]["killed"] = True
                            meta["status"], meta["stage"] = "failed", None
                            meta["error"] = "the fake turnaround service stopped (test switch)"
                return self.send_json({"fail_runs": STATE["fail_runs"]})
            return self.send_json({"error": "Not found."}, 404)
        except UserError as error:
            self.send_json({"error": str(error)}, 422)
        except ValueError:
            self.send_json({"error": "That request could not be read."}, 400)
        except Exception as error:
            self.send_json({"error": f"{type(error).__name__}: {error}"[:300]}, 500)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--work", default="/tmp/e2e/fake-turnaround")
    parser.add_argument("--mixamo", default=MIXAMO_DIR, help="the Mixamo clip folder to serve, read-only")
    parser.add_argument("--mixamo-limit", type=int, default=0, help="expose only the first N clips")
    parser.add_argument("--rigged", default=RIGGED_FIXTURE, help="the rigged GLB this app answers as its rig")
    parser.add_argument("--analyze-delay", type=float, default=0.0,
                        help="seconds every POST /api/analyze takes (a test switch: a slow picture read)")
    args = parser.parse_args()
    root = Path(args.work)
    STATE["work"], STATE["out"] = root / "work", root / "out"
    STATE["mixamo"], STATE["mixamo_limit"], STATE["rigged"] = Path(args.mixamo), args.mixamo_limit, Path(args.rigged)
    STATE["analyze_delay"] = args.analyze_delay
    for folder in (STATE["work"], STATE["out"]):
        folder.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    log(f"serving on http://127.0.0.1:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
