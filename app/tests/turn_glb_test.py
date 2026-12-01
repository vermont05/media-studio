#!/home/vermont/Hunyuan3D-2/.venv/bin/python
"""engines/hunyuan3d/workers/turn_glb.py, unit-tested on the script itself: a textured GLB turned 180° keeps its texture,
its x and z are negated, and every primitive carries vertex normals (smooth, baked); a 90° turn moves a
model's longest side from X to Z; a bad angle refuses and the file is left as it was.

Run:  python3 tests/turn_glb_test.py   (it re-runs itself on the Hunyuan3D-2 venv, the one with trimesh)
Nothing here touches a GPU, a real box, or a port: the script runs on GLBs in a temp dir under /tmp.
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT.parent / "engines" / "hunyuan3d" / "workers" / "turn_glb.py"
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"

try:
    import numpy as np
    import trimesh
    from PIL import Image
except ImportError:  # only the Hunyuan3D-2 venv has trimesh, like the thumbnails' python
    os.execv(HY_PYTHON, [HY_PYTHON, "-I", os.path.abspath(__file__), *sys.argv[1:]])


# ---------------------------------------------------------------- the fixtures

def textured_glb(path):
    """A real textured GLB: a tall box with a UV-mapped picture on it, off-centre so a turn is measurable."""
    mesh = trimesh.creation.box(extents=(2.0, 4.0, 1.0))
    mesh.apply_translation((0.3, -1.0, 0.2))
    points = mesh.vertices[:, :2]
    uv = (points - points.min(0)) / (points.max(0) - points.min(0))
    mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.texture.SimpleMaterial(
        image=Image.new("RGB", (8, 8), (200, 60, 60))))
    mesh.export(path, file_type="glb")
    return path


def nose_glb(path):
    """A body with a nose sticking out toward +X: which axis is longest says which way it faces, so a
    90° turn must move that length from X to Z."""
    body = trimesh.creation.box(extents=(1.0, 3.0, 1.0))
    nose = trimesh.creation.box(extents=(1.5, 0.4, 0.4))
    nose.apply_translation((1.2, 0.0, 0.0))
    trimesh.Scene({"body": body, "nose": nose}).export(path, file_type="glb")
    return path


def vertices(path):
    """The file's vertex positions, sorted by row: the same set of points, whatever order the export wrote."""
    mesh = trimesh.load(path, force="mesh", process=False)
    return np.sort(np.asarray(mesh.vertices, dtype=np.float64), axis=0)


def glb_json(path):
    """A GLB's JSON chunk, the same way solidify.py reads it."""
    data = Path(path).read_bytes()
    assert data[:4] == b"glTF", "the answer is not a glTF binary"
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + length])


def check(condition, note):
    print(f"ok  {note}")
    assert condition, note


def turn(path, degrees):
    answer = subprocess.run([sys.executable, "-I", str(SCRIPT), str(path), str(degrees)],
                            capture_output=True, text=True, timeout=120)
    check(answer.returncode == 0, f"turn {degrees}° answered: {(answer.stdout or answer.stderr).strip()[:120]}")


# ---------------------------------------------------------------- the test

def main():
    tmp = Path(tempfile.mkdtemp(prefix="turn-glb-"))

    print("== (a) a textured GLB turned 180° keeps its texture, bakes the turn, gains smooth normals")
    model = textured_glb(tmp / "hero.glb")
    before, doc_before = vertices(model), glb_json(model)
    check(not all("NORMAL" in (primitive.get("attributes") or {})
                  for mesh in doc_before["meshes"] for primitive in mesh["primitives"]),
          "the fixture starts without vertex normals, so (b) proves the script adds them")
    turn(model, 180)
    after, doc = vertices(model), glb_json(model)
    mirrored = before * np.array([-1.0, 1.0, -1.0])   # a 180° turn about +Y: x and z negated, y kept
    check(np.allclose(after, np.sort(mirrored, axis=0)),
          "x and z are negated, y kept: every vertex is where a +Y turn puts it")
    check(len(after) == len(before), f"no vertex was dropped: {len(before)} -> {len(after)}")
    check(bool(doc.get("images")), "the GLB still carries its texture image")
    check(any("baseColorTexture" in (material.get("pbrMetallicRoughness") or {}) for material in doc.get("materials", [])),
          "the material still points at it")
    primitives = [primitive for mesh in doc["meshes"] for primitive in mesh["primitives"]]
    check(primitives and all("NORMAL" in (primitive.get("attributes") or {}) for primitive in primitives),
          "every primitive carries vertex normals")
    check(not (tmp / "hero.turning.glb").exists(), "the temp file the export used is gone")
    check(abs(doc["accessors"][primitives[0]["attributes"]["NORMAL"]]["max"][1]) <= 1.0
          and abs(doc["accessors"][primitives[0]["attributes"]["NORMAL"]]["min"][1]) <= 1.0,
          "the normals are unit-length (their y stays within ±1)")

    print("== (b) a 90° turn about +Y moves the nose from X to Z, and a full circle lands back home")
    nose = nose_glb(tmp / "nose.glb")
    start = vertices(nose)
    front = trimesh.load(nose, force="mesh", process=False).bounds
    check((front[1] - front[0])[0] > (front[1] - front[0])[2], f"the nose points along X: {front[1] - front[0]}")
    turn(nose, 90)
    size = (lambda b: b[1] - b[0])(trimesh.load(nose, force="mesh", process=False).bounds)
    check(size[2] > size[0], f"turned 90°, the long side reads along Z: {size}")
    turn(nose, 270)   # 90 + 270 = 360: back to the way it came
    check(np.allclose(vertices(nose), start), "a full circle lands on the same vertices (floats kept)")

    print("== (c) a bad angle refuses and the file is left as it was")
    quiet = textured_glb(tmp / "quiet.glb")
    keep = vertices(quiet)
    for degrees in ("45", "0", "360"):
        answer = subprocess.run([sys.executable, "-I", str(SCRIPT), str(quiet), degrees],
                                capture_output=True, text=True, timeout=120)
        check(answer.returncode != 0 and "90, 180, or 270" in (answer.stderr + answer.stdout),
              f"a {degrees}° turn is refused: {(answer.stderr or answer.stdout).strip()[:80]}")
    check(np.allclose(vertices(quiet), keep), "the refused file kept its vertices")

    print("== TURN-GLB OK")


if __name__ == "__main__":
    main()
