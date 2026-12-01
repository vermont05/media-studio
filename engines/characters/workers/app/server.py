#!/usr/bin/env python
"""Local web app: paste a turnaround sheet, generate a textured model, browse the results.

Run with the Hunyuan3D-2 venv:  ~/Hunyuan3D-2/.venv/bin/python ~/Hunyuan3D-2/turnaround/app/server.py
There is no login: anyone who can reach the port can use the GPU and see the results.
"""
import argparse
import hashlib
import importlib
import json
import mimetypes
import os
import queue
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from PIL import Image, ImageOps

import media  # app/media.py: media jobs (LTX Studio's video tab) run on this app's queue
import chat  # app/chat.py: the chat tab talks to the Qwen server directly, on its own request thread

APP = Path(__file__).resolve().parent
ROOT = APP.parent
sys.path.insert(0, str(ROOT))
STATIC = APP / "static"
OUT = ROOT / "out"
WORK = ROOT / "work"
HOME = Path.home()
# Defaults fit the machine this was built on; another machine sets these in its launcher (see em680/start.sh).
HUNYUAN_DIR = Path(os.environ.get("TURNAROUND_HY3DGEN_DIR", HOME / "Hunyuan3D-2"))  # holds the hy3dgen package
HUNYUAN_PYTHON = Path(os.environ.get("TURNAROUND_SHAPE_PYTHON", HUNYUAN_DIR / ".venv/bin/python"))
WAN_DIR = Path(os.environ.get("TURNAROUND_WAN_DIR", HOME / "Wan2GP"))
WAN_PYTHON = Path(os.environ.get("TURNAROUND_PAINT_PYTHON", WAN_DIR / ".venv/bin/python"))
# Pixal3D's own pipeline (TencentARC/Pixal3D, official weights): shape AND texture, exactly what EM680's Mesh Studio runs
# (seed 42, 12 steps a stage, 1024 cascade, 1M faces, 4096 texture). ~/pixal3d-native/NOTES.md has the install.
NATIVE_DIR = Path(os.environ.get("TURNAROUND_PIXAL3D_DIR", HOME / "pixal3d-native"))
NATIVE_PYTHON = Path(os.environ.get("TURNAROUND_PIXAL3D_PYTHON", NATIVE_DIR / ".venv/bin/python"))
TEXTURES = ("native", "supratex")   # Pixal3D runs: its own texture (default), or the older SUPRA-Tex repaint when asked
RIG_PYTHON = Path(os.environ.get("TURNAROUND_RIG_PYTHON", HOME / "src/mia-env/bin/python"))  # Make-It-Animatable's environment
NODE = Path(os.environ.get("TURNAROUND_NODE", HOME / "opt/node/bin/node"))
RIG_EXPORT = Path(os.environ.get("TURNAROUND_RIG_EXPORT", HOME / "src/rig-runner/rig_export.mjs"))
MIXAMO_CLIPS = Path(os.environ.get("TURNAROUND_MIXAMO_CLIPS", HOME / "src/mixamo-clips"))  # private: never commit or publish these
RIG_DIR = Path(os.environ.get("TURNAROUND_RIG_DIR", HOME / "src/mesh2motion-app/dist"))  # the built Mesh2Motion site

MAX_UPLOAD = 40 * 1024 * 1024
MAX_MEDIA_UPLOAD = 300 * 1024 * 1024  # video uploads for the media tab; sheets stay at 40 MB
MAX_MESH_UPLOAD = 200 * 1024 * 1024  # a model imported for rigging (/api/import-mesh) is a mesh, not a sheet
EXTENT = 1.99  # the frame's longest side, as solidify.py in/back puts every finished model
IMPORT_FILE = "imported.glb"  # the finished-model file an imported run holds, for rigged_glb / auto_rig
TURNS = (0, 90, 180, 270)  # how far an imported model is turned about +Y to face the front
ANALYSIS_VERSION = "v2"
ANALYZE_TIMEOUT = 600
STEP_TIMEOUT = 1800
RIG_TIMEOUT = 300
EXPORT_TIMEOUT = 300
POSE_TIMEOUT = 3600  # up to three image edits, plus loading the model
HAND_FACES = 150000  # the replaced-hands model is simplified to this many faces before the hands are evened out to match
# Hand replacement options for A-pose runs: name -> (default, lowest, highest). Fingers is 4 or 5.
HAND_OPTIONS = {"thickness": (1.6, 1.0, 2.0), "wrist": (1.0, 0.8, 1.4), "smooth": (1.5, 0.0, 3.0)}
MAX_KEEP = 500
MAX_EXPORT_CLIPS = 50
MIN_FREE_VRAM_MIB = int(os.environ.get("TURNAROUND_MIN_FREE_VRAM_MIB", 8000))  # the shape step peaks at 5.7 GiB
WORK_MAX_AGE = 24 * 3600
VIEW_NAMES = ("front", "left", "back", "right")
LABELS = VIEW_NAMES + ("skip",)
VIEW_ORDER = ("front", "right", "back", "left")
POSES = ("drawn", "apose", "apose_view")   # apose_view: A-pose kept in the drawing's own perspective (Pixal3D only)
APOSES = ("apose", "apose_view")
POSE_TARGETS = ("frontback", "left", "right", "four")
# /api/redraw (the studio wizard's pose-only runs): apose_view = one picture, its own angle; apose_four = a four-view
# A-pose sheet; threequarter = ONE ¾-view A-pose figure drawn from all the views (the PLAN's flow c).
REDRAW_TARGETS = ("apose_view", "apose_four", "threequarter")
REDRAW_LAYOUT = {"apose_view": "view", "apose_four": "four", "threequarter": "threequarter"}
THREEQUARTER_YAW = 40.0   # the angle pose_views.py --layout threequarter draws, and solidify.py turns back by
ENGINES = ("auto", "pixal3d", "multiview")  # auto: Pixal3D for a description or one picture, multi-view for a sheet of views
MAX_TEXT = 1000
POSE_LAYOUT = "four"  # new A-pose runs draw all four views in one image edit, so they agree (pose_views.py --layout)
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Texture styles, in the order they are painted and listed: (output file, paint_mv.py flags).
STYLES = {"hybrid": ("textured_hybrid.glb", ["--hybrid"]), "inferred": ("textured_inferred.glb", []), "projection": ("textured.glb", ["--project"])}
PBR = "textured_pbr.glb"  # Pixal3D runs: SUPRA-Tex's PBR texture
VERSION_LABELS = {
    "textured_hybrid.glb": "Hybrid", "textured_inferred.glb": "Inferred", "textured.glb": "Projection", "textured_project.glb": "Projection",
    "textured_before_fix.glb": "Projection, old blend", "textured_stock.glb": "Front reference only",
    "textured_pbr.glb": "Pixal3D, PBR texture", "shape.glb": "Shape", "shape_4view.glb": "Shape, 4 views", "shape_3view.glb": "Shape, 3 views",
    "imported.glb": "Uploaded model",
}
ENV = {**os.environ, "U2NET_HOME": os.environ.get("U2NET_HOME", str(WAN_DIR / "ckpts/rembg")), "PYTHONPATH": str(HUNYUAN_DIR)}

jobs = queue.Queue()
meta_lock = threading.Lock()
analysis_lock = threading.Lock()
review_lock = threading.Lock()
rig_lock = threading.Lock()
convert_lock = threading.Lock()
export_lock = threading.Lock()
server_port = 8090


class UserError(Exception):
    """A problem to show the user as is."""


media.attach(sys.modules[__name__])  # media shares this module's error type, meta helpers and VRAM check (see media.py)
chat.attach(sys.modules[__name__])  # chat shares this module's error type, so a bad chat request is a plain 422 (see chat.py)


def read_meta(run_dir):
    try:
        return json.loads((run_dir / "meta.json").read_text())
    except (OSError, ValueError):
        return {}


def update_meta(run_dir, **fields):
    with meta_lock:
        meta = read_meta(run_dir)
        meta.update(fields)
        temp = run_dir / "meta.json.tmp"
        temp.write_text(json.dumps(meta, indent=2))
        temp.replace(run_dir / "meta.json")


def last_error_line(text):
    lines = [line.strip() for line in text.replace("\r", "\n").splitlines() if line.strip()]
    for line in reversed(lines):
        if "Error" in line or "error" in line:
            return line[:300]
    return lines[-1][:300] if lines else "The step failed without any output."


CANCELLED = set()   # names of running runs the user cancelled: their current step is killed, no later step starts


class Cancelled(Exception):   # not a UserError: the hands/rig steps catch those and carry on
    pass


def run_step(command, cwd, log_path, timeout=STEP_TIMEOUT):
    run_name = Path(log_path).parent.name
    if run_name in CANCELLED:
        raise Cancelled("Cancelled.")
    with open(log_path, "a") as log:
        log.write(f"\n$ {' '.join(map(str, command))}\n")
        log.flush()
        # its own process group, so a cancel stops the step and anything it started
        step = subprocess.Popen(list(map(str, command)), cwd=cwd, env=ENV, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.time() + timeout
        while step.poll() is None:
            if run_name in CANCELLED or time.time() > deadline:
                try:
                    os.killpg(step.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                step.wait()
                if run_name in CANCELLED:
                    log.write("\ncancelled\n")
                    raise Cancelled("Cancelled.")
                raise UserError(f"The step ran past the {timeout // 60} minute limit and was stopped.")
            time.sleep(0.5)
        code = step.returncode
    if code != 0:
        raise UserError(last_error_line(Path(log_path).read_text(errors="replace")[-8000:]))


def free_vram_mib():
    if shutil.which("nvidia-smi"):
        output = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True, check=True).stdout
        return int(output.split()[0])
    # AMD: the amdgpu driver's counters for the card with the most VRAM, which is the one the launcher selects.
    cards = []
    for device in Path("/sys/class/drm").glob("card*/device"):
        try:
            total, used = (int((device / f"mem_info_vram_{name}").read_text()) for name in ("total", "used"))
        except (OSError, ValueError):
            continue
        cards.append((total, total - used))
    if not cards:
        raise UserError("Couldn't find a GPU to check its free memory.")
    return max(cards)[1] // 2**20


def face_front_flags(meta, flip=False):
    """solidify.py in's turn flags for a picture that isn't a front view (layout "view"): always measured from the
    model's shoulder line. The angle a ¾ redraw asked for (view_yaw) is not used: Qwen does not hold it (asked for 40°,
    the drawings came out 15–30°, and on the other side), and adding native Pixal3D's half turn to it on top of --flip
    turned models round twice (a ¾ Mr. Incredible stood 110° off). solidify.py measures after any flip."""
    if meta.get("layout") != "view":
        return []
    return ["--face-front"]


def pose_step(run_dir, meta, log, seconds):
    """The A-pose redraw and its cut-outs: pose_views.py -> pose/, matte_views.py -> views/. Shared by a full run's
    pose stage and by a pose-only run (/api/redraw), where the picture it makes is the whole result."""
    start = time.time()
    (run_dir / "pose").mkdir(exist_ok=True)
    run_step([WAN_PYTHON, ROOT / "pose_views.py", run_dir / "original", run_dir / "pose", f"--targets={','.join(meta['pose_targets'])}", f"--keep={meta.get('keep', '')}", f"--seed={meta.get('seed', 42)}",
              f"--layout={meta.get('layout', 'split')}", f"--text={meta.get('text', '')}", f"--yaw={meta.get('view_yaw') or THREEQUARTER_YAW}"], WAN_DIR, log, POSE_TIMEOUT)
    for old in (run_dir / "views").glob("*.png"):
        old.unlink()
    run_step([HUNYUAN_PYTHON, ROOT / "matte_views.py", run_dir / "pose", run_dir / "views"], ROOT, log)
    seconds["pose"] = round(time.time() - start, 1)


def process(run_dir):
    log = run_dir / "job.log"
    views = run_dir / "views"
    seconds = {}
    try:
        free = free_vram_mib()
        if free < MIN_FREE_VRAM_MIB:
            raise UserError(f"Only {free / 1024:.1f} GiB of VRAM is free and this needs about {MIN_FREE_VRAM_MIB / 1024:.0f} GiB. "
                            "Stop whatever is using the GPU, such as basalt, then generate again.")
        meta = read_meta(run_dir)
        if meta.get("status") == "cancelled":   # cancelled while it waited in the queue
            return
        if meta.get("pose_only"):   # /api/redraw: the pose step is the whole run; no review gate — the wizard is the review
            update_meta(run_dir, status="running", stage="pose")
            pose_step(run_dir, meta, log, seconds)
            update_meta(run_dir, status="done", stage=None, seconds=seconds, pose_approved=True)
            return
        if meta.get("pose") in APOSES and not meta.get("pose_approved"):  # the pose images wait for approval before any 3D work
            update_meta(run_dir, status="running", stage="pose")
            pose_step(run_dir, meta, log, seconds)
            try:  # how well the views agree, for the review screen; a failure here mustn't block the review
                if meta.get("engine") != "pixal3d":   # one view has nothing to drift from
                    run_step([HUNYUAN_PYTHON, ROOT / "view_drift.py", views, "--json", run_dir / "drift.json", "--overlay", run_dir / "drift.png"], ROOT, log)
            except UserError:
                pass
            update_meta(run_dir, status="review", stage=None, seconds=seconds)
            return
        seconds = meta.get("seconds", {})
        update_meta(run_dir, status="running", stage="shape")
        if meta.get("engine") == "pixal3d":
            hands_error = build_pixal3d(run_dir, meta, log, seconds)
            rig_error = None
            if meta.get("rig_after", True):   # rigging is optional: a caller that sends rig:false rigs later, or never
                update_meta(run_dir, stage="rig", seconds=seconds)
                start = time.time()
                try:
                    rigged_glb(run_dir.name, PBR)
                    seconds["rig"] = round(time.time() - start, 1)
                except UserError as error:
                    rig_error = str(error)
            update_meta(run_dir, status="done", stage=None, seconds=seconds, rig_error=rig_error, hands_error=hands_error)
            return
        start = time.time()
        run_step([HUNYUAN_PYTHON, ROOT / "shape_mv.py", views, run_dir / "shape.glb"], ROOT, log)
        seconds["shape"] = round(time.time() - start, 1)
        meta = read_meta(run_dir)
        references = ",".join(meta["references"])
        for style in meta.get("styles", ["projection"]):
            output, flags = STYLES[style]
            update_meta(run_dir, stage=f"paint_{style}", seconds=seconds)
            start = time.time()
            run_step([WAN_PYTHON, ROOT / "paint_mv.py", views, run_dir / "shape.glb", run_dir / output, *flags, "--references", references], WAN_DIR, log)
            seconds[f"paint_{style}"] = round(time.time() - start, 1)
        hands_error = None
        if (meta.get("pose") in APOSES or meta.get("posed")) and meta.get("hands"):  # a failed hand replacement keeps the drawn hands
            update_meta(run_dir, stage="hands", seconds=seconds)
            start = time.time()
            try:
                replace_hands(run_dir, meta, log)
                seconds["hands"] = round(time.time() - start, 1)
            except UserError as error:
                hands_error = f"The original hands were kept: {error}"
        rig_error = None
        if meta.get("pose") in APOSES and meta.get("rig_after", True):  # a rig failure must not cost the finished model
            update_meta(run_dir, stage="rig", seconds=seconds)
            start = time.time()
            try:
                rigged_glb(run_dir.name, STYLES[meta.get("styles", ["hybrid"])[0]][0])
                seconds["rig"] = round(time.time() - start, 1)
            except UserError as error:
                rig_error = str(error)
        update_meta(run_dir, status="done", stage=None, seconds=seconds, rig_error=rig_error, hands_error=hands_error)
    except Cancelled:
        update_meta(run_dir, status="cancelled", stage=None, error="Cancelled.", seconds=seconds)
    except UserError as error:
        update_meta(run_dir, status="failed", stage=None, error=str(error), seconds=seconds)
    except Exception as error:
        update_meta(run_dir, status="failed", stage=None, error=f"{type(error).__name__}: {error}"[:300], seconds=seconds)


def texture_choice(body):
    """Pixal3D's own texture unless SUPRA-Tex was asked for by name."""
    return "supratex" if body.get("texture") == "supratex" else "native"


def build_native_pixal3d(run_dir, meta, log, seconds, work, front):
    """Pixal3D's own pipeline, shape and texture, exactly as EM680 runs it; the model is only scaled, centred and (for a
    picture in its own perspective) turned to face the front, never repainted. Replaced hands need a repaint, so they are
    kept as drawn here (SUPRA-Tex can replace them). Returns the reason the hands were kept, or None."""
    start = time.time()
    run_step([NATIVE_PYTHON, NATIVE_DIR / "run.py", front, work / "native.glb", f"--seed={meta.get('seed', 42)}"], NATIVE_DIR, log)
    turn = face_front_flags(meta, flip=True)   # --flip turns its -Z frame first; the turn is measured after it
    # in: measures the frame (centre, scale, turn) into solid.json and builds the closed shape the "Shape" version shows
    run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "in", work / "native.glb", work / "solid.glb", "--flip", *turn], ROOT, log)
    shutil.copyfile(work / "solid.glb", run_dir / "shape.glb")
    # no "paint" stage: Pixal3D already painted it; this only moves the textured model into the frame (seconds)
    # back: the textured model itself into the pipeline's frame, texture untouched
    run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "back", work / "native.glb", work / "solid.json", run_dir / PBR], ROOT, log)
    # the model quality stage (model_qa.py): its automatic fixes (floating fragments, normals) and checks, on record in
    # <model>.qa.json; a failed hard check fails the build with the reason
    run_step([HUNYUAN_PYTHON, ROOT / "model_qa.py", "build", run_dir / PBR], ROOT, log)
    for stale in [*run_dir.glob("*.joints.json"), *run_dir.glob("*.joints.weights.bin")]:
        stale.unlink()
    shutil.rmtree(run_dir / "rigged", ignore_errors=True)
    seconds["shape"] = round(time.time() - start, 1)   # Pixal3D shape + texture, closed shape, frame
    if meta.get("hands"):
        return "The original hands were kept: Pixal3D's own texture can't paint replaced hands yet. Turn on SUPRA-Tex to replace them."
    return None


def build_pixal3d(run_dir, meta, log, seconds):
    """One A-pose front picture -> Pixal3D shape -> one closed surface -> MANO hands (optional) -> SUPRA-Tex PBR texture.
    The hands go in before the texture, so SUPRA-Tex paints them from the picture with the rest. Returns the reason the
    hands were kept, or None."""
    work = run_dir / "pixal3d"
    work.mkdir(exist_ok=True)
    front = run_dir / "views" / "front.png"
    if meta.get("texture") != "supratex":   # native unless SUPRA-Tex was asked for (runs from before the option too)
        return build_native_pixal3d(run_dir, meta, log, seconds, work, front)
    start = time.time()
    run_step([WAN_PYTHON, ROOT / "pixal3d_run.py", "shape", front, work / "raw.glb", f"--seed={meta.get('seed', 42)}"], WAN_DIR, log)
    turn = face_front_flags(meta)   # a picture in its own perspective or a ¾ view: measure the turn to face the front
    run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "in", work / "raw.glb", work / "solid.glb", *turn], ROOT, log)
    shutil.copyfile(work / "solid.glb", run_dir / "shape.glb")
    seconds["shape"] = round(time.time() - start, 1)
    hands_error, joints = None, None
    if meta.get("hands"):
        update_meta(run_dir, stage="hands", seconds=seconds)
        start = time.time()
        try:
            joints = work / "before.joints.json"
            run_step([RIG_PYTHON, ROOT / "rig_joints.py", work / "solid.glb", joints], ROOT, log, RIG_TIMEOUT)
            options = meta["hands"]
            report_path = work / "fit.json"
            run_step([RIG_PYTHON, ROOT / "hands_template.py", work / "solid.glb", joints, work / "mano.glb", "--source", "mano",
                      "--fingers", options["fingers"], "--finger-thickness", options["thickness"], "--wrist-thickness", options["wrist"],
                      "--hand-smooth", options["smooth"], "--report", report_path], ROOT, log)
            problem = hand_check(json.loads(report_path.read_text()))
            if problem:
                raise UserError(problem)
            run_step([HUNYUAN_PYTHON, ROOT / "hand_density.py", work / "mano.glb", work / "mano.hands.npz", joints, work / "hands_shape.glb",
                      "--max-faces", HAND_FACES, "--report", work / "density.json"], ROOT, log)
            density = json.loads((work / "density.json").read_text())
            if not density["watertight"] or density["pieces"] != 1:
                raise UserError("evening out the hands' triangles broke the mesh.")
            shutil.copyfile(work / "hands_shape.glb", run_dir / "shape.glb")
            shutil.copyfile(work / "mano.hands.npz", run_dir / "hands.npz")
            (work / "mano.glb").unlink(missing_ok=True)
            seconds["hands"] = round(time.time() - start, 1)
        except UserError as error:
            hands_error, joints = f"The original hands were kept: {error}", None
            (run_dir / "hands.npz").unlink(missing_ok=True)
    update_meta(run_dir, stage="paint_pbr", seconds=seconds)
    start = time.time()
    run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "out", run_dir / "shape.glb", work / "solid.json", work / "texture_in.glb"], ROOT, log)
    run_step([WAN_PYTHON, ROOT / "pixal3d_run.py", "texture", work / "texture_in.glb", front, work / "texture_out.glb", f"--seed={meta.get('seed', 42)}"], WAN_DIR, log)
    run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "back", work / "texture_out.glb", work / "solid.json", work / "textured.glb"], ROOT, log)
    if joints:   # the picture's drawn hand lines land on the new fingers: repaint them in the forearm's skin colour
        run_step([RIG_PYTHON, ROOT / "paint_hands.py", work / "textured.glb", joints, run_dir / PBR, "--hands", run_dir / "hands.npz"], ROOT, log)
    else:
        shutil.copyfile(work / "textured.glb", run_dir / PBR)
    for scratch in ("texture_in.glb", "texture_out.glb", "textured.glb", "hands_shape.glb"):
        (work / scratch).unlink(missing_ok=True)
    for stale in [*run_dir.glob("*.joints.json"), *run_dir.glob("*.joints.weights.bin")]:
        stale.unlink()
    shutil.rmtree(run_dir / "rigged", ignore_errors=True)
    seconds["paint_pbr"] = round(time.time() - start, 1)
    return hands_error


def hand_check(report):
    """Why a replaced-hands mesh can't be used, or None when it passes."""
    merged, moved = report.get("merged", {}), report.get("body_moved", {})
    if not merged.get("watertight") or merged.get("pieces") != 1:
        return "the new mesh wasn't one closed surface."
    if merged.get("dropped_faces", 0) > 1000:   # loose scraps are dropped; a whole loose part (a finger) is not acceptable
        return "part of the new mesh came loose."
    if merged.get("longest_edge_cells", 0) > 8:
        return "the new mesh had a spike."
    if max(moved.get("lost_max", 0), moved.get("added_max", 0)) > 0.02:
        return "the body away from the hands changed shape."
    if not 0.97 <= merged.get("volume_vs_body", 1) <= 1.03:
        return "the new hands changed the body's size too much."
    if any(report.get("arm_touches_body", {}).values()):
        return "an arm touches the body, so the hand couldn't be cut free."
    return None


def replace_hands(run_dir, meta, log):
    """Swap the drawn hands for fitted MANO hands, repaint, and copy the original paint back. The finished files replace
    the run's only after every step and check passes; the originals stay in hands/ for comparison."""
    options = meta["hands"]
    work = run_dir / "hands"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    outputs = [STYLES[style][0] for style in meta.get("styles", ["hybrid"])]
    for name in ["shape.glb", *outputs]:
        shutil.copyfile(run_dir / name, work / f"before_{name}")
    joints = work / "before.joints.json"
    run_step([RIG_PYTHON, ROOT / "rig_joints.py", work / f"before_{outputs[0]}", joints], ROOT, log, RIG_TIMEOUT)
    report_path = work / "fit.json"
    run_step([RIG_PYTHON, ROOT / "hands_template.py", run_dir / "shape.glb", joints, work / "mano.glb", "--source", "mano",
              "--fingers", options["fingers"], "--finger-thickness", options["thickness"], "--wrist-thickness", options["wrist"],
              "--hand-smooth", options["smooth"], "--report", report_path], ROOT, log)
    problem = hand_check(json.loads(report_path.read_text()))
    if problem:
        raise UserError(problem)
    hands = work / "mano.hands.npz"
    run_step([HUNYUAN_PYTHON, ROOT / "hand_density.py", work / "mano.glb", hands, joints, work / "shape.glb",
              "--max-faces", HAND_FACES, "--report", work / "density.json"], ROOT, log)
    density = json.loads((work / "density.json").read_text())
    if not density["watertight"] or density["pieces"] != 1:
        raise UserError("evening out the hands' triangles broke the mesh.")
    references = ",".join(meta["references"])
    for style in meta.get("styles", ["hybrid"]):
        output, flags = STYLES[style]
        run_step([WAN_PYTHON, ROOT / "paint_mv.py", run_dir / "views", work / "shape.glb", work / output, *flags, "--references", references], WAN_DIR, log)
        run_step([RIG_PYTHON, ROOT / "transfer_paint.py", work / f"before_{output}", work / output, work / f"copied_{output}"], ROOT, log)
        run_step([RIG_PYTHON, ROOT / "paint_hands.py", work / f"copied_{output}", joints, work / f"final_{output}", "--hands", hands], ROOT, log)
    for stale in [*run_dir.glob("*.joints.json"), *run_dir.glob("*.joints.weights.bin")]:
        stale.unlink()
    shutil.rmtree(run_dir / "rigged", ignore_errors=True)
    shutil.copyfile(hands, run_dir / "hands.npz")
    shutil.copyfile(work / "shape.glb", run_dir / "shape.glb")
    for output in outputs:
        score = work / Path(output).with_suffix(".json")
        if score.exists():
            shutil.copyfile(score, run_dir / score.name)
        shutil.copyfile(work / f"final_{output}", run_dir / output)
    for scratch in [work / "mano.glb", *work.glob("copied_*.glb"), *work.glob("final_*.glb"), *(work / output for output in outputs)]:
        scratch.unlink(missing_ok=True)


def hand_options(value):
    """Checked hand replacement options from a request, or None to keep the drawn hands."""
    if value is None or value is False:
        return None
    if not isinstance(value, dict):
        raise UserError("The hand options aren't readable.")
    options = {"fingers": 5 if value.get("fingers", 5) in (5, "5") else 4 if value.get("fingers") in (4, "4") else None}
    if options["fingers"] is None:
        raise UserError("Hands have 4 or 5 fingers.")
    for name, (default, low, high) in HAND_OPTIONS.items():
        try:
            number = float(value.get(name, default))
        except (TypeError, ValueError):
            raise UserError(f"The hand {name} isn't a number.")
        if not low <= number <= high:
            raise UserError(f"The hand {name} must be between {low} and {high}.")
        options[name] = round(number, 2)
    return options


def worker():
    while True:
        item = jobs.get()
        if isinstance(item, tuple):  # ("media", job_dir): one queue and one worker, so the GPU never runs two jobs at once
            try:
                media.run(item[1])
            except Exception as error:  # a worker that died would leave every later job waiting in the queue
                media.update_meta(item[1], status="failed", stage=None, progress=None, error=f"{type(error).__name__}: {error}"[:300])
        else:
            try:
                process(item)
            finally:
                CANCELLED.discard(item.name)


def analyze(data):
    if not data:
        raise UserError("No image was received.")
    upload_id = uuid.uuid4().hex
    folder = WORK / upload_id
    # The same picture is read the same way: the studio wizard analyses a picture, then its redraw sends the same
    # bytes again. A copy of the first answer comes back at once (a run consumes its upload folder, so each caller
    # gets a folder of its own); the cache lives in WORK, so it expires with the other work folders.
    # ANALYSIS_VERSION is part of the key: when the analysis changes (v2: BiRefNet on the GPU + solid alpha), old answers
    # made the old way are never handed out again
    cached = WORK / "analysis-cache" / f"{hashlib.sha256(data).hexdigest()}-{ANALYSIS_VERSION}"
    if (cached / "analysis.json").is_file():
        shutil.copytree(cached, folder)
        return analysis_answer(upload_id, folder)
    folder.mkdir(parents=True)
    upload = folder / "upload"
    upload.write_bytes(data)
    with analysis_lock:
        try:
            result = subprocess.run([str(HUNYUAN_PYTHON), str(ROOT / "analyze_sheet.py"), str(upload), str(folder)], cwd=ROOT, env=ENV,
                                    capture_output=True, text=True, timeout=ANALYZE_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise UserError("Finding the views took too long and was stopped.")
    upload.unlink(missing_ok=True)
    if result.returncode != 0:
        shutil.rmtree(folder, ignore_errors=True)
        if result.returncode in (-9, 137):   # SIGKILL: on this box that is the kernel's out-of-memory killer
            raise UserError("Reading the picture ran out of memory and was stopped. Try again, or tell it what the picture is.")
        raise UserError(last_error_line(result.stderr))
    try:
        shutil.rmtree(cached, ignore_errors=True)
        shutil.copytree(folder, cached)
    except OSError:
        pass   # only a speed-up: the answer stands without it
    return analysis_answer(upload_id, folder)


def analysis_answer(upload_id, folder):
    analysis = json.loads((folder / "analysis.json").read_text())
    return {"id": upload_id, "sheet": f"work/{upload_id}/sheet.png",
            "figures": [{"file": f["file"], "url": f"work/{upload_id}/{f['file']}", "label": f["label"]} for f in analysis["figures"]]}


def unique_run_name(requested):
    base = re.sub(r"[^a-z0-9]+", "-", (requested or "").lower()).strip("-")[:48] or time.strftime("sheet-%Y%m%d-%H%M%S")
    name, suffix = base, 2
    while (OUT / name).exists():
        name, suffix = f"{base}-{suffix}", suffix + 1
    return name


def material_key(mesh):
    """What one geometry is painted with, as a key: geometries sharing it can merge into one without losing
    their look, which is what the viewer and the rig page read as a single model. A .glb read back keeps its
    picture on the material, named by the material's kind; a plain coloured one keeps its face colours."""
    import numpy as np
    visual = getattr(mesh, "visual", None)
    material = getattr(visual, "material", None)
    picture = None
    for name in ("image", "baseColorTexture"):
        picture = getattr(material, name, None)
        if picture is not None:
            break
    if picture is not None:
        data = picture.tobytes() if hasattr(picture, "tobytes") else np.asarray(picture).tobytes()
        return "picture:" + hashlib.md5(data).hexdigest()
    faces = getattr(visual, "face_color", None)
    colors = np.asarray(faces) if faces is not None else np.zeros(0)
    return f"color:{getattr(material, 'name', '') or ''}:{hashlib.md5(colors.tobytes()).hexdigest()}"


def import_mesh(upload_id, filename, name, turn):
    """A model the user uploads becomes a run of its own, so the rig routes (auto_rig, rigged_glb, export_clips)
    read it exactly as they read a finished turnaround model. The frame is the one solidify.py in/back leaves the
    pipeline's models in: one scene in world space, Y up, facing +Z, bounds centred on the origin, longest side
    1.99, textures kept. The run is finished the moment it is written — nothing of it joins the GPU queue."""
    import numpy as np
    import trimesh  # slow to import, and only this needs it
    source = WORK / upload_id / "upload.glb"
    data = source.read_bytes()
    if len(data) > MAX_MESH_UPLOAD:
        raise UserError(f"That model is larger than {MAX_MESH_UPLOAD // 2**20} MB.")
    if data[:4] != b"glTF":
        raise UserError("Import a .glb model (a glTF binary).")
    if turn not in TURNS:
        raise UserError("Turn the model by 0, 90, 180, or 270 degrees.")
    try:
        loaded = trimesh.load(source, process=False)
    except Exception as error:
        raise UserError(f"That .glb could not be read ({type(error).__name__}: {str(error)[:200]})")
    meshes = loaded.dump(concatenate=False) if isinstance(loaded, trimesh.Scene) else [loaded]
    meshes = [item for item in meshes if len(item.faces)]
    if not meshes:
        raise UserError("That .glb has no triangles in it.")
    lo = np.min([item.bounds[0] for item in meshes], axis=0)
    hi = np.max([item.bounds[1] for item in meshes], axis=0)
    centre, size = (lo + hi) / 2, hi - lo
    scale = EXTENT / float(size.max())
    if not np.isfinite(scale) or scale <= 0:
        raise UserError("That .glb has no size to fit.")
    # centre and scale as solidify.py does, then turn about +Y: a model facing `turn` degrees from +Z (toward +X)
    # ends up facing the front, which is what the hands and the rig read.
    matrix = np.eye(4)
    matrix[:3, :3] *= scale
    matrix[:3, 3] = -centre * scale
    angle = np.radians(-turn)
    yaw = np.eye(4)
    yaw[0, 0], yaw[0, 2], yaw[2, 0], yaw[2, 2] = np.cos(angle), np.sin(angle), -np.sin(angle), np.cos(angle)
    matrix = yaw @ matrix
    for item in meshes:
        item.apply_transform(matrix)
    groups, order = {}, []
    for item in meshes:  # parts painted alike merge into one geometry: the viewer shows the first geometry it
        key = material_key(item)   # finds, and the rig page matches its predicted weights against one mesh
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    meshes = [trimesh.util.concatenate(groups[key]) if len(groups[key]) > 1 else groups[key][0] for key in order]
    run_dir = OUT / unique_run_name(f"{(name or Path(filename).stem)}-import")
    run_dir.mkdir(parents=True)
    try:
        trimesh.Scene(meshes).export(run_dir / IMPORT_FILE)
        if not (run_dir / IMPORT_FILE).is_file():
            raise UserError("That .glb could not be rebuilt.")
        update_meta(run_dir, status="done", stage=None, created=time.time(), source="import", seconds={},
                    turn=turn, pose="drawn", notes=[])
    except UserError:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    shutil.rmtree(WORK / upload_id, ignore_errors=True)
    return {"run": run_dir.name, "file": IMPORT_FILE}


def generate(body):
    engine = body.get("engine", "auto")
    if engine not in ENGINES:
        raise UserError("That 3D method isn't known.")
    text = str(body.get("text") or "").strip()[:MAX_TEXT]
    if text:
        return generate_from_text(body, text, engine)
    upload_id = str(body.get("id", ""))
    folder = WORK / upload_id
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
        raise UserError("That upload has expired. Paste the image again.")
    labels = body.get("labels")
    if not isinstance(labels, dict):
        raise UserError("The view labels are missing.")
    analysis = json.loads((folder / "analysis.json").read_text())
    files = {figure["file"] for figure in analysis["figures"]}
    if set(labels) != files or any(label not in LABELS for label in labels.values()):
        raise UserError("The view labels don't match this image. Paste the image again.")
    chosen = {label: file for file, label in labels.items() if label != "skip"}
    if len(chosen) != sum(label != "skip" for label in labels.values()):
        raise UserError("Each view can be used only once. Set the extra one to Skip.")
    if "front" not in chosen:
        raise UserError("Mark one figure as Front. The texture needs it.")
    pose = body.get("pose", "apose")
    if pose not in POSES:
        raise UserError("That pose option isn't known.")
    posed = bool(body.get("posed"))   # a wizard picture already in A-pose: the hands may be replaced, and nothing is re-posed
    # An A-pose picture may still be drawn turned ("Redraw in A-pose, keep its angle" keeps a 3/4 drawing's ~37 degrees and
    # records no angle): its model is measured and turned to face the front as it is built (layout "view" below), not
    # only later by the rig step. On an A-pose the measure is reliable, and a front picture measures ~0.
    view = str(body.get("view") or "")
    try:
        view_yaw = None if body.get("view_yaw") is None else float(body["view_yaw"])
    except (TypeError, ValueError):
        raise UserError("The picture's turn isn't a number.")
    three_quarter = pose == "drawn" and view == "threequarter"   # a wizard ¾ picture: one picture shows the front and the side
    if engine == "auto":
        engine = "pixal3d" if len(chosen) == 1 else "multiview"
    if pose == "drawn" and len(chosen) == 1:   # one picture as drawn: Pixal3D builds it straight from the picture (no redraw)
        engine = "pixal3d"
    if pose == "apose_view":   # one picture in its own perspective: only the single-picture model reads that
        engine = "pixal3d"
    if three_quarter:   # built from ONE ¾ picture, so it is the single-picture engine's route, with the angle known
        engine = "pixal3d"
    styles = ["pbr"] if engine == "pixal3d" else body.get("styles", ["hybrid"])
    if engine == "multiview":
        if not isinstance(styles, list) or not styles or any(style not in STYLES for style in styles):
            raise UserError("Choose at least one texture style.")
        styles = [style for style in STYLES if style in styles]
    hands = hand_options(body.get("hands")) if (pose in APOSES or posed) else None

    run_dir = OUT / unique_run_name(body.get("name"))
    views = run_dir / "views"
    views.mkdir(parents=True)
    originals = views
    if pose in APOSES:
        originals = run_dir / "original"
        originals.mkdir()
    for label, file in chosen.items():
        shutil.copyfile(folder / file, originals / f"{label}.png")
    mirrored = None
    sides = {"left": "right", "right": "left"}
    present = [side for side in sides if side in chosen]
    if len(present) == 1 and pose == "drawn":  # the fourth view gives the shape step a better read of the far side
        mirrored = sides[present[0]]
        ImageOps.mirror(Image.open(views / f"{present[0]}.png")).save(views / f"{mirrored}.png")
    shutil.copyfile(folder / "sheet.png", run_dir / "sheet.png")
    references = list(VIEW_ORDER) if pose in APOSES else [view for view in VIEW_ORDER if view in chosen]
    update_meta(run_dir, status="queued", stage=None, created=time.time(), references=references, mirrored=mirrored, styles=styles, pose=pose,
                keep=str(body.get("keep", ""))[:MAX_KEEP], pose_targets=["four"] if pose in APOSES else [], seed=42, hands=hands, texture=texture_choice(body),
                engine=engine, layout="view" if (pose == "apose_view" or three_quarter or (posed and engine == "pixal3d")) else "front" if engine == "pixal3d" else POSE_LAYOUT,
                posed=posed, view=view or None, view_yaw=view_yaw if three_quarter else None, rig_after=body.get("rig", True) is not False)
    shutil.rmtree(folder, ignore_errors=True)
    jobs.put(run_dir)
    return {"run": run_dir.name}


def generate_from_text(body, text, engine):
    """A character from a description: drawn in A-pose (front only for Pixal3D, a four-view turnaround for multi-view)."""
    engine = "pixal3d" if engine == "auto" else engine
    styles = ["pbr"]
    if engine == "multiview":
        styles = body.get("styles", ["hybrid"])
        if not isinstance(styles, list) or not styles or any(style not in STYLES for style in styles):
            raise UserError("Choose at least one texture style.")
        styles = [style for style in STYLES if style in styles]
    run_dir = OUT / unique_run_name(body.get("name") or " ".join(text.split()[:5]))
    (run_dir / "views").mkdir(parents=True)
    (run_dir / "original").mkdir()
    update_meta(run_dir, status="queued", stage=None, created=time.time(), references=list(VIEW_ORDER), mirrored=None, styles=styles, pose="apose",
                keep=str(body.get("keep", ""))[:MAX_KEEP], pose_targets=["four"], seed=42, hands=hand_options(body.get("hands")),
                texture=texture_choice(body), engine=engine, layout="front" if engine == "pixal3d" else POSE_LAYOUT, text=text,
                rig_after=body.get("rig", True) is not False)
    jobs.put(run_dir)
    return {"run": run_dir.name}


def redraw(body):
    """POST /api/redraw: the studio wizard's pose-only run — the picture(s) in, the re-posed picture(s) out, nothing
    else, so a step of the wizard is one cheap GPU job the user can redo as often as they like. No review gate: the
    wizard *is* the review (the user accepts the picture or redraws it), and every redraw stays in the library.
    target: apose_view = one picture redrawn in A-pose keeping its own angle; apose_four = a four-view A-pose sheet
    (from one picture or from a sheet: all its views); threequarter = ONE ¾-view A-pose figure drawn from the views."""
    upload_id = str(body.get("id", ""))
    folder = WORK / upload_id
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
        raise UserError("That upload has expired. Paste the image again.")
    target = str(body.get("target", ""))
    if target not in REDRAW_TARGETS:
        raise UserError("That redraw option isn't known.")
    labels = body.get("labels")
    if not isinstance(labels, dict):
        raise UserError("The view labels are missing.")
    analysis = json.loads((folder / "analysis.json").read_text())
    files = {figure["file"] for figure in analysis["figures"]}
    if set(labels) != files or any(label not in LABELS for label in labels.values()):
        raise UserError("The view labels don't match this image. Paste the image again.")
    chosen = {label: file for file, label in labels.items() if label != "skip"}
    if len(chosen) != sum(label != "skip" for label in labels.values()):
        raise UserError("Each view can be used only once. Set the extra one to Skip.")
    if "front" not in chosen:
        raise UserError("Mark one figure as Front. The redraw needs it.")
    if target == "apose_view" and len(chosen) > 1:
        raise UserError("Keeping the picture's own angle redraws one picture, not a sheet. Choose the four-view sheet.")
    run_dir = OUT / unique_run_name(body.get("name") or f"redraw-{target}")
    (run_dir / "views").mkdir(parents=True)
    originals = run_dir / "original"
    originals.mkdir()
    for label, file in chosen.items():
        shutil.copyfile(folder / file, originals / f"{label}.png")
    shutil.copyfile(folder / "sheet.png", run_dir / "sheet.png")
    layout = REDRAW_LAYOUT[target]
    update_meta(run_dir, status="queued", stage=None, created=time.time(), references=list(VIEW_ORDER), mirrored=None,
                styles=[], pose="apose", pose_only=True, redraw_target=target, keep=str(body.get("keep", ""))[:MAX_KEEP],
                pose_targets=["four"], seed=random.randrange(2 ** 31), hands=None, texture=texture_choice(body),
                engine="pixal3d" if layout in ("view", "threequarter") else "multiview", layout=layout,
                view_yaw=THREEQUARTER_YAW if target == "threequarter" else None)
    shutil.rmtree(folder, ignore_errors=True)   # the upload folder is this run's, as in generate()
    jobs.put(run_dir)
    return {"run": run_dir.name, "target": target, "layout": layout, "view_yaw": THREEQUARTER_YAW if target == "threequarter" else None}


def cancel_run(body):
    """Stop a run: a queued one or one waiting for its pose review is cancelled at once; a running one has its current
    step killed and stops there (the worker marks it cancelled)."""
    name = str(body.get("run", ""))
    run_dir = OUT / name
    if not SAFE_NAME.match(name) or not run_dir.is_dir():
        raise UserError("That run no longer exists.")
    with review_lock:
        status = read_meta(run_dir).get("status")
        if status in ("queued", "review"):
            update_meta(run_dir, status="cancelled", stage=None, error="Cancelled.")
        elif status == "running":
            CANCELLED.add(name)
        else:
            raise UserError("That run has already finished.")
    return {"run": name, "status": "cancelled" if status != "running" else "cancelling"}


def review_pose(body):
    """Approve the re-posed views so the 3D steps start, or redraw some of them."""
    name = str(body.get("run", ""))
    run_dir = OUT / name
    if not SAFE_NAME.match(name) or not run_dir.is_dir():
        raise UserError("That run no longer exists.")
    with review_lock:
        meta = read_meta(run_dir)
        if meta.get("status") != "review":
            raise UserError("That run isn't waiting for review.")
        if body.get("action") == "cancel":
            update_meta(run_dir, status="cancelled", stage=None, error="Cancelled.")
            return {"run": name}
        if body.get("action") == "approve":
            update_meta(run_dir, status="queued", pose_approved=True)
        elif body.get("action") == "redo":
            targets = body.get("targets")
            if not isinstance(targets, list) or not targets or any(target not in POSE_TARGETS for target in targets):
                raise UserError("Choose at least one view to redraw.")
            if meta.get("layout", "split") in ("four", "front", "view"):
                targets = ["four"]  # one image: redrawn whole
            update_meta(run_dir, status="queued", pose_targets=[target for target in POSE_TARGETS if target in targets],
                        keep=str(body.get("keep", ""))[:MAX_KEEP], seed=random.randrange(2**31))
        else:
            raise UserError("That action isn't known.")
    jobs.put(run_dir)
    return {"run": name}


def obj_zip(run, file):
    """A run's GLB as a ZIP of OBJ, material and texture, the form Mixamo accepts. Built once per model."""
    glb = OUT / run / file
    if not SAFE_NAME.match(run) or not SAFE_NAME.match(file) or not file.endswith(".glb") or not glb.is_file():
        raise UserError("That model no longer exists.")
    target = glb.with_suffix(".obj.zip")
    with convert_lock:
        if not target.exists() or target.stat().st_mtime < glb.stat().st_mtime:
            import trimesh  # slow to import, and only this needs it
            mesh = trimesh.load(glb, force="mesh", process=False)
            text, textures = trimesh.exchange.obj.export_obj(mesh, include_normals=True, include_texture=True, return_texture=True, mtl_name="model.mtl")
            temp = target.with_suffix(".tmp")
            with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("model.obj", text)
                for name, data in textures.items():
                    archive.writestr(name, data)
            temp.replace(target)
    return target


def rigged_glb(run, file):
    """A run's model with skeleton and starter animations. Built once per model by driving the rig page headlessly."""
    glb = OUT / run / file
    if not SAFE_NAME.match(run) or not SAFE_NAME.match(file) or not file.endswith(".glb") or not glb.is_file():
        raise UserError("That model no longer exists.")
    if not NODE.exists() or not RIG_EXPORT.exists():
        raise UserError("The rig exporter isn't installed on this machine.")
    target = OUT / run / "rigged" / file  # a subfolder, so the 3D viewer's list of versions stays as it was
    prepare_rig(run, file)   # before the rig page loads the model: making the rig may turn the model file
    with export_lock:
        ensure_normals(glb)   # any route (auto-rig, markers, an uploaded model): never rig a model that shades flat
        if not target.exists() or target.stat().st_mtime < glb.stat().st_mtime:
            run_step([NODE, RIG_EXPORT, f"http://localhost:{server_port}", run, file, target], RIG_EXPORT.parent, OUT / run / "job.log", EXPORT_TIMEOUT)
            # the rig page can fail to load a big texture and export a white model: put the source's textures back
            run_step([HUNYUAN_PYTHON, ROOT / "glb_textures.py", glb, target], ROOT, OUT / run / "job.log")
            # Rigging must never change the surface: the rigged model has to be as whole as the model it came from (no new
            # holes, nothing split off). seam_cut.py, which dropped the triangles joining a fused fist to the hip, did both
            # (a hole in Goku's right hand, the hand split off), so it is out of the pipeline; this check stays.
            # the model quality stage's rig checks: as whole as the model [hard], facing the front, feet level
            run_step([HUNYUAN_PYTHON, ROOT / "model_qa.py", "rig", glb, target, OUT / run / f"{glb.stem}.joints.json"],
                     ROOT, OUT / run / "job.log")
            # feet on the floor in every clip: the reference human's straight legs put a bent-legged character's below it
            run_step([HUNYUAN_PYTHON, ROOT / "ground_clips.py", target], ROOT, OUT / run / "job.log")
    return target


def export_clips(body):
    """The rigged model with library clips added. Returns where to download it."""
    run, file, clips = str(body.get("run", "")), str(body.get("file", "")), body.get("clips")
    if not isinstance(clips, list) or not 1 <= len(clips) <= MAX_EXPORT_CLIPS or not all(isinstance(c, str) and re.fullmatch(r"[0-9a-f]{32}", c) and (MIXAMO_CLIPS / f"{c}.json").is_file() for c in clips):
        raise UserError(f"Choose between 1 and {MAX_EXPORT_CLIPS} library clips.")
    rigged = rigged_glb(run, file)
    ids = sorted(set(clips))
    name = f"{Path(file).stem}-{hashlib.sha256(','.join(ids).encode()).hexdigest()[:10]}.glb"
    target = rigged.parent / name
    with export_lock:
        if not target.exists() or target.stat().st_mtime < rigged.stat().st_mtime:
            import glb_clips  # turnaround/glb_clips.py
            importlib.reload(glb_clips)
            glb_clips.add_clips(rigged, MIXAMO_CLIPS, ids, target)
            run_step([HUNYUAN_PYTHON, ROOT / "ground_clips.py", target], ROOT, OUT / run / "job.log")   # the library clips too
    return {"url": f"runs/{run}/rigged/{name}"}


def auto_rig(body):
    """The joints and weights the rig page builds the rig from, for one of a run's models (prepare_rig makes them)."""
    name, file = str(body.get("run", "")), str(body.get("file", ""))
    if not SAFE_NAME.match(name) or not SAFE_NAME.match(file) or not file.endswith(".glb") or not (OUT / name / file).is_file():
        raise UserError("That model no longer exists.")
    prepare_rig(name, file)
    return json.loads((OUT / name / f"{Path(file).stem}.joints.json").read_text())


def prepare_rig(name, file):
    """Make a model's rig once (and again whenever the model changes): the same rig a user gets from Place rig markers, with
    the markers placed automatically. Make-It-Animatable predicts the joints; a model standing turned (a 3/4 drawing, an
    import) is turned to face the front and predicted again; the predicted elbows, wrists, knees, chin and groin become the
    eight markers; marker_rig.py then builds the Mixamo-shaped skeleton, the bone-heat weights (tail and other far parts
    on the hips) and its own facing check. If the marker rig fails, the predicted rig is kept, as before.
    Called before the rig page loads the model (rigged_glb), since it may turn the model file."""
    glb = OUT / name / file
    cached = OUT / name / f"{glb.stem}.joints.json"
    if not RIG_PYTHON.exists():
        raise UserError("The auto-rigger isn't installed on this machine.")
    with rig_lock:
        weights = cached.with_suffix(".weights.bin")
        if weights.exists() and cached.exists() and cached.stat().st_mtime >= glb.stat().st_mtime:
            return
        run_dir = OUT / name
        log = run_dir / "job.log"
        run_step([RIG_PYTHON, ROOT / "rig_joints.py", glb, cached], ROOT, log, RIG_TIMEOUT)
        # Face the front: the rig page and every clip assume the model looks down +z. The turn is read off the predicted
        # joints (left minus right at the elbows and knees); the model and its closed shape turn, and the joints are
        # predicted again on the turned model.
        for _ in range(2):
            yaw = joints_yaw(json.loads(cached.read_text()))
            if abs(yaw) < 4:
                break
            turn_run_model(run_dir, glb, yaw)
            with open(log, "a") as out:
                out.write(f"\nauto-rig: the model stood turned {yaw:.1f} degrees; turned it to face the front\n")
            run_step([RIG_PYTHON, ROOT / "rig_joints.py", glb, cached], ROOT, log, RIG_TIMEOUT)
        predicted = json.loads(cached.read_text())
        markers = predicted_markers(predicted)
        if markers is None:
            return
        chin = neck_chin(closed_shape(run_dir, glb), markers, predicted["bbox"])
        if chin is not None:
            with open(log, "a") as out:
                out.write(f"\nauto-rig: chin from the neck's shape at y {chin:.3f} (the predicted head joint: {markers['chin'][1]:.3f})\n")
            markers["chin"][1] = chin
        keep = run_dir / "rigwork" / f"{glb.stem}.predicted.joints.json"
        keep.parent.mkdir(exist_ok=True)
        shutil.copyfile(cached, keep)
        shutil.copyfile(weights, keep.with_suffix(".bin"))
        try:
            apply_markers(run_dir, glb, markers)
        except UserError as error:   # keep the predicted rig rather than no rig
            shutil.copyfile(keep, cached)
            shutil.copyfile(keep.with_suffix(".bin"), weights)
            with open(log, "a") as out:
                out.write(f"\nauto-rig: the marker rig failed ({error}); kept the predicted rig\n")
            return
        update_meta(run_dir, rig="auto-markers")


def predicted_markers(rig):
    """The eight rig markers (model x, y) read off Make-It-Animatable's predicted joints — front_view.py's suggestion."""
    try:
        j = rig["joints"]
        lo, hi = rig["bbox"]
        h = hi[1] - lo[1]
        xy = lambda bone: [float(j[bone]["head"][0]), float(j[bone]["head"][1])]
        return {"chin": xy("Head"), "groin": [float(j["Hips"]["head"][0]), float(j["Hips"]["head"][1]) - 0.04 * h],
                "LeftElbow": xy("LeftForeArm"), "RightElbow": xy("RightForeArm"), "LeftWrist": xy("LeftHand"),
                "RightWrist": xy("RightHand"), "LeftKnee": xy("LeftLeg"), "RightKnee": xy("RightLeg")}
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def neck_chin(shape_path, markers, bbox):
    """The chin height read off the body: the joint predictor learned human heads, and on a big-headed character (a
    Mewtwo) it put the head joint at the eyes, so the lower face rode on the collarbones. Horizontal slices of the closed
    shape between the elbows and the top of the head give the width of the outer outline around the chin marker's x; the
    chin marker goes at the narrowest, the neck (where the user put it on a Mewtwo whose rig came out right; on a human
    it lands just under the jaw). None (keep the predicted chin) when there is no clear neck: a beard or a collar."""
    import numpy as np, trimesh
    try:
        mesh = trimesh.load(shape_path, force="mesh")
    except Exception:
        return None
    lo, hi = float(bbox[0][1]), float(bbox[1][1])
    height = hi - lo
    cx = float(markers["chin"][0])
    bottom = (markers["LeftElbow"][1] + markers["RightElbow"][1]) / 2
    ys = np.arange(bottom, hi - 0.04 * height, 0.008 * height)
    widths = []
    for y in ys:
        section = mesh.section(plane_origin=[0, y, 0], plane_normal=[0, 1, 0])
        width = 0.0
        if section is not None:
            loops = [(loop[:, 0].min(), loop[:, 0].max()) for loop in section.discrete]
            spans = [high - low for low, high in loops if low <= cx <= high]
            if not spans and loops:   # a head turned in a 3/4 drawing puts the chin beside the neck: the nearest outline
                low, high = min(loops, key=lambda span: abs((span[0] + span[1]) / 2 - cx))
                spans = [high - low] if abs((low + high) / 2 - cx) < 0.15 * height else []
            width = max(spans) if spans else 0.0
        widths.append(width)
    widths = np.array(widths)
    if len(widths) < 8:
        return None
    smooth = np.array([np.median(widths[max(0, i - 1):i + 2]) for i in range(len(widths))])
    search = ys <= markers["chin"][1] + 0.1 * height   # the neck is below or near the predicted chin, never at the crown
    candidates = np.where(search & (smooth > 0.01 * height))[0]
    if not len(candidates):
        return None
    neck = candidates[np.argmin(smooth[candidates])]
    above = smooth[neck:]
    head_width = float(above.max())
    if smooth[neck] > 0.6 * head_width or smooth[:neck + 1].max() < 1.5 * smooth[neck]:   # no clear neck
        return None
    return float(ys[neck])


def turn_run_model(run_dir, glb, yaw):
    """Turn a model and its closed shape about +Y by yaw (yaw_files' sign), dropping its stale marker picture."""
    yaw_files([glb, closed_shape(run_dir, glb)], yaw)
    for stale in (glb.with_name(f"{glb.stem}.front.png"), glb.with_name(f"{glb.stem}.front.json")):
        stale.unlink(missing_ok=True)
    meta = read_meta(run_dir)
    update_meta(run_dir, turn=round((float(meta.get("turn") or 0) + yaw) % 360, 1))


def joints_yaw(rig):
    """Degrees the predicted skeleton stands turned about +Y, with marker_rig.py's sign (yaw_files(paths, yaw) faces it +Z)."""
    import numpy as np
    joints = rig.get("joints") or {}
    lateral = np.zeros(3)
    for left, right in (("LeftArm", "RightArm"), ("LeftUpLeg", "RightUpLeg")):   # tails: the elbows and the knees
        if left not in joints or right not in joints:
            continue
        v = np.array(joints[left]["tail"], float) - np.array(joints[right]["tail"], float)
        v[1] = 0
        lateral += v / max(np.linalg.norm(v), 1e-9)
    if not lateral.any():
        return 0.0
    return float(np.degrees(np.arctan2(lateral[2], lateral[0])))


MARKERS = ("chin", "groin", "LeftElbow", "RightElbow", "LeftWrist", "RightWrist", "LeftKnee", "RightKnee")


def run_model(run, file):
    if not SAFE_NAME.match(run) or not SAFE_NAME.match(file) or not file.endswith(".glb") or not (OUT / run / file).is_file():
        raise UserError("That model no longer exists.")
    return OUT / run / file


def front_view(run, file):
    """The model's orthographic front picture to place rig markers on (front_view.py), built once per model version."""
    glb = run_model(run, file)
    target = glb.with_name(f"{glb.stem}.front.png")
    with rig_lock:
        if not target.exists() or target.stat().st_mtime < glb.stat().st_mtime or not target.with_suffix(".json").exists():
            run_step([RIG_PYTHON, ROOT / "front_view.py", glb, target], ROOT, OUT / run / "job.log", RIG_TIMEOUT)
    return target


def rig_markers(body):
    """Rig a model from the user's markers (marker_rig.py: skeleton from the markers, weights through the body), replacing
    its auto-rig; the rigged GLB is rebuilt from it. The old rig files move to rig-old-<time>/ in the run."""
    run, file = str(body.get("run", "")), str(body.get("file", ""))
    glb = run_model(run, file)
    markers = body.get("markers")
    if not isinstance(markers, dict) or any(not (isinstance(markers.get(k), list) and len(markers[k]) == 2) for k in MARKERS):
        raise UserError("Place all eight markers.")
    markers = {k: [float(markers[k][0]), float(markers[k][1])] for k in MARKERS}
    run_dir = OUT / run
    joints = run_dir / f"{glb.stem}.joints.json"
    with rig_lock, export_lock:
        stash = run_dir / f"rig-old-{time.strftime('%Y%m%d-%H%M%S')}"
        for old in (joints, joints.with_suffix(".weights.bin"), run_dir / "rigged"):
            if old.exists():
                stash.mkdir(exist_ok=True)
                shutil.move(str(old), str(stash / old.name))
        apply_markers(run_dir, glb, markers)
    update_meta(run_dir, rig="markers", rig_version=f"markers-{time.time():.0f}")
    rigged_glb(run, file)
    return {"run": run, "file": file, "rig": "markers"}


def ensure_guide(run_dir, glb):
    """The learned rig (Make-It-Animatable's predicted joints and weights) marker_rig.py leans on: it keeps the arms off the
    shoulder blades, the hips and the legs. prepare_rig saves it when the automatic rig runs; a model rigged only by
    placing points (rigging is opt-in, so that is now the usual way) never had it, and its weights then went without
    every learned limit. Predict it here when it is missing. Returns its path, or None when it can't be made."""
    guide = run_dir / "rigwork" / f"{glb.stem}.predicted.joints.bin"
    if guide.is_file():
        return guide
    if not RIG_PYTHON.exists():
        return None
    guide.parent.mkdir(exist_ok=True)
    info = guide.with_suffix(".json")   # <stem>.predicted.joints.json
    try:
        run_step([RIG_PYTHON, ROOT / "rig_joints.py", glb, info], ROOT, run_dir / "job.log", RIG_TIMEOUT)
    except UserError as error:
        with open(run_dir / "job.log", "a") as out:
            out.write(f"\nmarker rig: no learned guide ({error}); weights without its limits\n")
        return None
    made = info.with_suffix(".weights.bin")   # rig_joints.py writes <json stem>.weights.bin next to the json
    if made.is_file():
        made.replace(guide)
    return guide if guide.is_file() else None


def apply_markers(run_dir, glb, markers):
    """marker_rig.py on a model: the skeleton from the eight markers, weights through its closed shape, then the model and
    its closed shape turned to face the front by the yaw it measures. Callers hold rig_lock."""
    joints = run_dir / f"{glb.stem}.joints.json"
    marker_file = run_dir / f"{glb.stem}.markers.json"
    marker_file.write_text(json.dumps(markers))
    level_feet(run_dir, glb, markers, run_dir / "job.log")   # both soles on the floor before the skeleton is built
    shape = closed_shape(run_dir, glb)
    command = [RIG_PYTHON, ROOT / "marker_rig.py", glb, marker_file, joints] + (["--shape", shape] if shape.is_file() else [])
    # the learned rig prepare_rig saved for this model (Make-It-Animatable, trained on Mixamo characters) caps how far the
    # upper arms reach into the torso: bone heat alone gave a broad back's shoulder blades to the arms
    guide = ensure_guide(run_dir, glb)
    if guide is not None:
        command += ["--guide", guide]
    run_step(command, ROOT, run_dir / "job.log", RIG_TIMEOUT)
    made = json.loads(joints.read_text())
    yaw = float(made.get("yaw_degrees") or 0)
    if yaw:   # the model stood turned (a 3/4 drawing): face it and its closed shape front, as the joints already are
        turn_run_model(run_dir, glb, yaw)
        marker_file.write_text(json.dumps(made["markers"]))
        for fresh in (joints, joints.with_suffix(".weights.bin")):   # newer than the turned model, or the auto-rig replaces them
            os.utime(fresh)


def closed_shape(run_dir, glb):
    """The closed single surface the marker rig's weights travel through, kept per model in rigwork/ (not beside the
    models, where it would show as a version): a copy of the run's shape.glb, or for a model without one (an uploaded
    GLB) one built once with solidify.py in (its frame is already the pipeline's, so in only seals it). turn_model turns
    it with the model."""
    work = run_dir / "rigwork"
    work.mkdir(exist_ok=True)
    solid = work / f"{glb.stem}.solid.glb"
    if not solid.is_file():
        if (run_dir / "shape.glb").is_file():
            shutil.copyfile(run_dir / "shape.glb", solid)
        else:
            run_step([HUNYUAN_PYTHON, ROOT / "solidify.py", "in", glb, solid], ROOT, run_dir / "job.log")
    return solid


def has_normals(path):
    """Whether every mesh in a GLB carries vertex normals (read from its JSON chunk only)."""
    import struct
    with open(path, "rb") as file:
        head = file.read(20)
        doc = json.loads(file.read(struct.unpack_from("<I", head, 12)[0]))
    prims = [prim for mesh in doc.get("meshes", []) for prim in mesh.get("primitives", [])]
    return bool(prims) and all("NORMAL" in prim.get("attributes", {}) for prim in prims)


def export_smooth(meshes, path):
    """Write meshes as a GLB with smooth vertex normals: area-weighted, shared by vertices at the same position, so the
    texture seams (a third of a Pixal3D model's vertices) shade as one surface. Without normals a viewer shades every
    triangle flat, and an animated model looks like crumpled foil at the slightest unevenness."""
    import numpy as np, trimesh
    for mesh in meshes:
        V, F = np.asarray(mesh.vertices), np.asarray(mesh.faces)
        _, inv = np.unique(np.round(V, 6), axis=0, return_inverse=True)
        inv = inv.ravel()
        face = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
        total = np.zeros((int(inv.max()) + 1, 3))
        for corner in range(3):
            np.add.at(total, inv[F[:, corner]], face)
        normals = total[inv]
        mesh.vertex_normals = normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)
    temp = Path(path).with_suffix(".writing.glb")
    trimesh.Scene(meshes).export(temp, include_normals=True)
    temp.replace(path)


def ensure_normals(glb):
    """Give a model smooth normals if it has none (vertices and their order unchanged). Its rig files, if any, are
    touched so they stay newer than the model and are not rebuilt."""
    if has_normals(glb):
        return
    import trimesh
    scene = trimesh.load(glb, process=False)
    export_smooth(scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene], glb)
    for kept in (glb.with_name(f"{glb.stem}.joints.json"), glb.with_name(f"{glb.stem}.joints.weights.bin")):
        if kept.exists():
            os.utime(kept)


def yaw_files(paths, degrees):
    """Turn GLBs in place about the vertical axis by `degrees` (textures kept, vertices baked, smooth normals)."""
    import numpy as np, trimesh
    t = np.radians(degrees)
    turn = np.eye(4); turn[0, 0], turn[0, 2], turn[2, 0], turn[2, 2] = np.cos(t), np.sin(t), -np.sin(t), np.cos(t)
    for path in paths:
        scene = trimesh.load(path, process=False)
        meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
        for mesh in meshes:
            mesh.apply_transform(turn)
        export_smooth(meshes, path)


FEET_LEVEL = 0.006    # of the height: a sole this close to the floor stands on it
FEET_MAX_LIFT = 0.06  # beyond this a raised foot is meant (a step, a kick): leave it
LEG_HALF_WIDTH = 0.08  # of the height: how far from its knee marker (sideways) a foot's skin can be


def level_feet(run_dir, glb, markers, log):
    """Both feet on the floor before rigging. A model built from a picture drawn from a low, turned camera can come out
    with one lower leg short, its sole floating above the floor while the knees stand level (Goku from a 3/4 A-pose
    redraw: the left sole 3.5 cm up, a 5 degree tilt at the soles, the knees within 1 degree), and every clip then keeps
    that foot in the air. That leg is stretched below its knee, just enough for the sole to reach the floor, fading to
    nothing at the knee; the model and its closed shape get the same change. A model already standing level, knees that
    aren't level (a kneel), or a foot lifted far (a step) are left alone. Returns the lift fixed, or 0."""
    import numpy as np, trimesh
    paths = [glb, closed_shape(run_dir, glb)]
    scene = trimesh.load(glb, process=False)
    meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
    V = np.concatenate([np.asarray(m.vertices) for m in meshes])
    floor, height = float(V[:, 1].min()), float(np.ptp(V[:, 1]))
    gx = float(markers["groin"][0])
    knees = {side: (float(markers[f"{side}Knee"][0]), float(markers[f"{side}Knee"][1])) for side in ("Left", "Right")}
    if abs(knees["Left"][1] - knees["Right"][1]) > 0.05 * abs(knees["Left"][0] - knees["Right"][0]) + 0.01 * height:
        return 0.0   # knees not level: a deliberate pose
    sign = {"Left": 1.0, "Right": -1.0}   # the character's left is +x
    def leg(points, side):   # below this knee, within a leg's width of it: a tail or a prop lying by the foot is not the foot
        return (((points[:, 0] - gx) * sign[side] > 0) & (points[:, 1] < knees[side][1])
                & (np.abs(points[:, 0] - knees[side][0]) < LEG_HALF_WIDTH * height))
    soles = {}
    for side in ("Left", "Right"):
        mine = leg(V, side)
        if not mine.any():
            return 0.0
        soles[side] = float(V[mine, 1].min())
    ground = min(soles.values())   # the two soles against each other, not the model's lowest point (Mewtwo's tail tip)
    plan = {}
    for side, sole in soles.items():
        lift = sole - ground
        if FEET_LEVEL * height < lift <= FEET_MAX_LIFT * height:
            plan[side] = (knees[side][1] - ground) / (knees[side][1] - sole)
    if not plan:
        return 0.0
    for path in paths:
        if not Path(path).is_file():
            continue
        scene = trimesh.load(path, process=False)
        parts = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
        for part in parts:
            P = np.array(part.vertices)
            for side, stretch in plan.items():
                mine = leg(P, side)
                knee_y = knees[side][1]
                P[mine, 1] = knee_y - (knee_y - P[mine, 1]) * stretch
            part.vertices = P
        export_smooth(parts, path)
    for stale in (glb.with_name(f"{glb.stem}.front.png"), glb.with_name(f"{glb.stem}.front.json")):
        stale.unlink(missing_ok=True)
    with open(log, "a") as out:
        out.write("\nfeet: " + ", ".join(f"{side} lower leg stretched x{stretch:.3f} to put its sole on the floor"
                                         for side, stretch in plan.items()) + "\n")
    return max(plan.values()) - 1.0


def turn_model(body):
    """Turn a run's model about the vertical axis (90/180/270 degrees) so it faces the front (+Z), texture kept; its closed
    shape turns with it, and its rig, rigged copies and marker picture are set aside, since they were built facing the
    old way."""
    run, file = str(body.get("run", "")), str(body.get("file", ""))
    glb = run_model(run, file)
    degrees = int(body.get("degrees", 0)) % 360
    if degrees not in (90, 180, 270):
        raise UserError("Turn by 90, 180 or 270 degrees.")
    import numpy as np, trimesh
    run_dir = OUT / run
    t = np.radians(degrees)
    turn = np.eye(4); turn[0, 0], turn[0, 2], turn[2, 0], turn[2, 2] = np.cos(t), np.sin(t), -np.sin(t), np.cos(t)
    with rig_lock, export_lock:
        stash = run_dir / f"rig-old-{time.strftime('%Y%m%d-%H%M%S')}"
        for old in [run_dir / f"{glb.stem}.joints.json", run_dir / f"{glb.stem}.joints.weights.bin", run_dir / "rigged",
                    run_dir / f"{glb.stem}.front.png", run_dir / f"{glb.stem}.front.json", run_dir / f"{glb.stem}.markers.json"]:
            if old.exists():
                stash.mkdir(exist_ok=True)
                shutil.move(str(old), str(stash / old.name))
        yaw_files([glb, closed_shape(run_dir, glb)], degrees)   # the model and the rig's own copy of its closed shape
    meta = read_meta(run_dir)
    update_meta(run_dir, turn=(int(meta.get("turn") or 0) + degrees) % 360, rig_version=f"turn-{time.time():.0f}")
    return {"run": run, "file": file, "turned": degrees}


def rig_reset(body):
    """Go back to the auto-rig: set the marker rig aside, so the next rig request predicts the joints again."""
    run, file = str(body.get("run", "")), str(body.get("file", ""))
    glb = run_model(run, file)
    run_dir = OUT / run
    joints = run_dir / f"{glb.stem}.joints.json"
    with rig_lock, export_lock:
        stash = run_dir / f"rig-old-{time.strftime('%Y%m%d-%H%M%S')}"
        for old in (joints, joints.with_suffix(".weights.bin"), run_dir / "rigged"):
            if old.exists():
                stash.mkdir(exist_ok=True)
                shutil.move(str(old), str(stash / old.name))
    update_meta(run_dir, rig="auto", rig_version=f"auto-{time.time():.0f}")
    return {"run": run, "file": file, "rig": "auto"}


def describe_run(run_dir):
    meta = read_meta(run_dir)
    versions = []
    glbs = {path.name: path for path in run_dir.glob("*.glb")}
    for name in [*VERSION_LABELS, *sorted(set(glbs) - set(VERSION_LABELS))]:
        if name in glbs:
            versions.append({"file": name, "label": VERSION_LABELS.get(name, name), "url": f"runs/{run_dir.name}/{name}?v={int(glbs[name].stat().st_mtime)}",  # a rebuilt file gets a new address, so pages don't show a stale copy
                             "bytes": glbs[name].stat().st_size, "path": str(glbs[name]).replace(str(HOME), "~", 1)})
    scores = {}
    for name in ("textured_hybrid.json", "textured.json", "textured_project.json"):
        try:
            for fit in json.loads((run_dir / name).read_text())["fits"].values():
                scores[fit["view"]] = fit[f"iou_{fit['view']}"]
            break
        except (OSError, ValueError, KeyError):
            continue
    views = [{"name": view, "url": f"runs/{run_dir.name}/views/{view}.png?v={int((run_dir / 'views' / f'{view}.png').stat().st_mtime)}", "score": scores.get(view), "mirrored": meta.get("mirrored") == view}
             for view in VIEW_ORDER if (run_dir / "views" / f"{view}.png").exists()]
    created = meta.get("created") or run_dir.stat().st_mtime
    return {"name": run_dir.name, "status": meta.get("status", "done" if versions else "failed"), "stage": meta.get("stage"), "error": meta.get("error"),
            "created": created, "seconds": meta.get("seconds", {}), "pose": meta.get("pose", "drawn"), "keep": meta.get("keep", ""), "versions": versions, "views": views, "hands": meta.get("hands"), "layout": meta.get("layout", "split"), "rig": meta.get("rig", "auto"), "rig_version": meta.get("rig_version", ""), "drift": read_drift(run_dir),
            "engine": meta.get("engine", "multiview"), "text": meta.get("text", ""), "source": meta.get("source"),
            "pose_only": bool(meta.get("pose_only")), "redraw_target": meta.get("redraw_target"),
            "posed": bool(meta.get("posed")), "view": meta.get("view"), "view_yaw": meta.get("view_yaw"),
            "notes": [note for note in (meta.get("hands_error"), meta.get("rig_error") and f"Rigging failed: {meta['rig_error']}") if note],
            "sheet": f"runs/{run_dir.name}/sheet.png" if (run_dir / "sheet.png").exists() else None,
            "qa": read_qa(run_dir)}


def read_qa(run_dir):
    """The model quality stage's reports (model_qa.py), one per model file that has one: {file: {"build": .., "rig": ..}}."""
    reports = {}
    for path in sorted(run_dir.glob("*.qa.json")):
        try:
            reports[path.name[:-len(".qa.json")] + ".glb"] = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
    return reports


def read_drift(run_dir):
    try:
        drift = json.loads((run_dir / "drift.json").read_text())
    except (OSError, ValueError):
        return None
    return {"height_pct": drift.get("height_drift_pct"), "mismatch": drift.get("mismatch"), "silhouette": drift.get("silhouette", {}),
            "overlay": f"runs/{run_dir.name}/drift.png?v={int((run_dir / 'drift.png').stat().st_mtime)}" if (run_dir / "drift.png").exists() else None}


def list_runs():
    runs = [describe_run(path) for path in OUT.iterdir() if path.is_dir() and SAFE_NAME.match(path.name)] if OUT.is_dir() else []
    return sorted(runs, key=lambda run: run["created"], reverse=True)


def prepare():
    OUT.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    media.prepare()
    for path in OUT.iterdir():  # nothing survives a restart: the queue lives in this process
        if path.is_dir() and read_meta(path).get("status") in ("queued", "running"):
            update_meta(path, status="failed", stage=None, error="The server restarted before this finished. Generate it again.")
    for path in WORK.iterdir():
        if path.is_dir() and time.time() - path.stat().st_mtime > WORK_MAX_AGE:
            shutil.rmtree(path, ignore_errors=True)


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

    def open_stream(self):
        """Headers of a reply that arrives piece by piece: no Content-Length, so it ends when the connection closes."""
        self.close_connection = True  # sends Connection: close, so curl -N and EventSource know the reply is over
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")  # a proxy in front of the app must not sit on the deltas
        self.send_header("Connection", "close")  # the stdlib leaves this out, and with no Content-Length it is the end marker
        self.end_headers()
        self.wfile.flush()

    def send_event(self, payload):
        """One Server-Sent Event, flushed as written: the browser shows each delta the moment it lands."""
        self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
        self.wfile.flush()

    def send_file(self, path, start=0, end=None):
        """The file, or bytes start..end of it, so a video player can seek (206 + Content-Range for a Range request)."""
        if not path.is_file():
            return self.send_json({"error": "Not found."}, 404)
        size = path.stat().st_size
        length = size if end is None else end - start + 1
        kind = "model/gltf-binary" if path.suffix == ".glb" else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200 if end is None else 206)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if end is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        with open(path, "rb") as source:
            source.seek(start)
            left = length   # copyfileobj's third argument is a chunk size, not a limit: copy exactly the bytes promised
            while left > 0:
                chunk = source.read(min(2**20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def byte_range(self, path):
        """The (start, end) a video's Range header asks for, or None for the whole file: only MP4 seeks."""
        header = self.headers.get("Range", "")
        size = path.stat().st_size
        if path.suffix != ".mp4" or not header.startswith("bytes="):
            return None
        first, _, last = header[6:].partition("-")
        try:
            start = int(first) if first else max(0, size - int(last))  # "bytes=-500" is the last 500 bytes
            stop = int(last) if first and last else size - 1
        except ValueError:
            return None
        return (start, stop) if 0 <= start <= stop < size else None

    def safe_file(self, base, parts, suffixes=(".png", ".glb", ".js", ".html", ".bin")):
        """base/parts, or None unless every part is a plain name and the file type is one the app serves."""
        if not parts or not all(SAFE_NAME.match(part) for part in parts):
            return None
        return base.joinpath(*parts) if Path(parts[-1]).suffix in suffixes else None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        parts = [part for part in path.split("/") if part]
        try:
            if not parts:
                return self.send_file(STATIC / "index.html")
            if parts == ["api", "runs"]:
                return self.send_json({"runs": list_runs()})
            if parts == ["api", "media"]:
                return self.send_json({"jobs": media.list_jobs()})
            if len(parts) == 2 and parts[0] == "mixamo-clips":
                target = MIXAMO_CLIPS / parts[1]
                return self.send_file(target if SAFE_NAME.match(parts[1]) and target.suffix in (".json", ".png") else MIXAMO_CLIPS / "missing")
            if parts[0] == "rig" or (parts[0] not in ("api", "static", "runs", "work", "media") and (RIG_DIR / parts[0]).is_dir()):  # Mesh2Motion also asks for files at the site root
                target = (RIG_DIR / unquote("/".join(parts[parts[0] == "rig":]))).resolve()
                return self.send_file(target if target.is_relative_to(RIG_DIR.resolve()) else RIG_DIR / "missing")
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "front-view":   # ?json=1: the pixel mapping + suggested markers
                picture = front_view(parts[2], parts[3])
                if "json=1" not in self.path.partition("?")[2]:
                    return self.send_file(picture)
                info = json.loads(picture.with_suffix(".json").read_text())
                placed = picture.with_name(picture.name.replace(".front.png", ".markers.json"))
                if placed.is_file():   # the user's last markers beat the picture's cached guess
                    info["suggest"] = json.loads(placed.read_text())
                return self.send_json(info)
            if len(parts) == 4 and parts[0] == "api" and parts[1] in ("obj", "rigged"):
                try:
                    return self.send_file((obj_zip if parts[1] == "obj" else rigged_glb)(parts[2], parts[3]))
                except UserError as error:
                    return self.send_json({"error": str(error)}, 404)
            if len(parts) >= 3 and parts[0] == "media":  # a media job's files, MP4 served by byte range so a player can seek
                target = self.safe_file(media.MEDIA, parts[1:], media.SERVE_SUFFIXES)
                if target is None:
                    return self.send_json({"error": "Not found."}, 404)
                span = self.byte_range(target)
                return self.send_file(target, *(span if span else (0, None)))
            roots = {"static": STATIC, "runs": OUT, "work": WORK}
            target = self.safe_file(roots[parts[0]], parts[1:]) if parts[0] in roots else None
            if target is None:
                return self.send_json({"error": "Not found."}, 404)
            self.send_file(target)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        try:
            if self.path == "/api/media/upload":  # a media upload is streamed straight to a file: 300 MB doesn't fit in memory twice
                suffix = Path(unquote(self.headers.get("X-Filename", ""))).suffix.lower()
                if suffix not in media.UPLOAD_SUFFIXES:
                    self.close_connection = True
                    return self.send_json({"error": "Upload a picture or a video (.png .jpg .jpeg .webp .mp4 .mov .webm)."}, 422)
                if length > MAX_MEDIA_UPLOAD:
                    self.close_connection = True
                    return self.send_json({"error": f"That file is larger than {MAX_MEDIA_UPLOAD // 2**20} MB."}, 413)
                return self.send_json({"upload": media.save_upload(self.rfile, suffix, length, MAX_MEDIA_UPLOAD)})
            if self.path == "/api/import-mesh":  # a model for the rig code, streamed to work/ like a media upload
                suffix = Path(unquote(self.headers.get("X-Filename", ""))).suffix.lower()
                if suffix != ".glb":
                    self.close_connection = True
                    return self.send_json({"error": "Import a .glb model."}, 422)
                upload_id = media.save_upload(self.rfile, suffix, length, MAX_MESH_UPLOAD)
                try:
                    turn = int(self.headers.get("X-Turn", "0"))
                except ValueError:
                    turn = -1
                return self.send_json(import_mesh(upload_id, unquote(self.headers.get("X-Filename", "")),
                                                  unquote(self.headers.get("X-Name", "")), turn))
            if self.path == "/api/chat" and length > 4 * chat.MAX_CHAT_CHARS:  # 4x: UTF-8 bytes and JSON escapes
                self.close_connection = True
                return self.send_json({"error": f"Keep the conversation under {chat.MAX_CHAT_CHARS} characters."}, 422)
            if length > MAX_UPLOAD:
                self.close_connection = True
                return self.send_json({"error": f"That image is larger than {MAX_UPLOAD // 2**20} MB."}, 413)
            data = self.rfile.read(length)
            if self.path == "/api/chat":  # answered here, on this request's own thread: the chat never joins the GPU queue
                return chat.chat(json.loads(data), self.send_event, self.open_stream)
            if self.path == "/api/analyze":
                return self.send_json(analyze(data))
            if self.path == "/api/generate":
                return self.send_json(generate(json.loads(data)))
            if self.path == "/api/redraw":
                return self.send_json(redraw(json.loads(data)))
            if self.path == "/api/export-clips":
                return self.send_json(export_clips(json.loads(data)))
            if self.path == "/api/rig-markers":
                return self.send_json(rig_markers(json.loads(data)))
            if self.path == "/api/turn-model":
                return self.send_json(turn_model(json.loads(data)))
            if self.path == "/api/rig-reset":
                return self.send_json(rig_reset(json.loads(data)))
            if self.path == "/api/autorig":
                return self.send_json(auto_rig(json.loads(data)))
            if self.path == "/api/cancel":
                return self.send_json(cancel_run(json.loads(data)))
            if self.path == "/api/pose":
                return self.send_json(review_pose(json.loads(data)))
            if self.path == "/api/media/video":
                answer = media.create_video(json.loads(data), WORK)
                jobs.put(("media", media.MEDIA / answer["job"]))  # the same queue as the 3D runs: the worker runs one job at a time
                return self.send_json(answer)
            if self.path in ("/api/media/swap", "/api/media/object"):
                create = media.create_swap if self.path.endswith("swap") else media.create_object
                answer = create(json.loads(data))
                jobs.put(("media", media.MEDIA / answer["job"]))
                return self.send_json(answer)
            self.send_json({"error": "Not found."}, 404)
        except UserError as error:
            self.send_json({"error": str(error)}, 422)
        except ValueError:
            self.send_json({"error": "That request could not be read."}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    global server_port
    server_port = args.port
    prepare()
    threading.Thread(target=worker, daemon=True).start()
    print(f"serving on http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
