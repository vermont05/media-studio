#!/home/vermont/Hunyuan3D-2/.venv/bin/python
"""The turnaround app's /api/import-mesh, unit-tested on the function itself: a textured GLB in, the
model the rig code expects out (its texture kept, bounds normalised, the facing turn applied), listed as
a run by describe_run, and the plain refusals (not a glTF, a bad turn, an empty model).

Run:  python3 tests/import_mesh_test.py   (it re-runs itself on the Hunyuan3D-2 venv, which is the one with trimesh)
Nothing here touches a GPU, a real run dir, or port 8090: the app module is imported with OUT/WORK
pointed at a temp dir under /tmp.
"""
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

APP = Path("/home/vermont/Hunyuan3D-2/turnaround/app")
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"

try:
    import numpy as np
    import trimesh
    from PIL import Image
except ImportError:  # only the Hunyuan3D-2 venv has trimesh, like the app itself runs on
    os.execv(HY_PYTHON, [HY_PYTHON, "-I", os.path.abspath(__file__), *sys.argv[1:]])

sys.path.insert(0, str(APP))
import server  # noqa: E402  (the module inserts the turnaround root on sys.path itself)


# ---------------------------------------------------------------- the fixtures

def textured_glb(path):
    """A real textured GLB: a tall box (2 x 4 x 1, so centring and scale are measurable) with a UV-mapped
    picture on it — the shape of thing a user exports from a game engine or Blender."""
    mesh = trimesh.creation.box(extents=(2.0, 4.0, 1.0))
    mesh.apply_translation((0.3, -1.0, 0.2))  # not centred: the import must centre it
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


def two_node_glb(path):
    """Two parts on two nodes, apart in space and painted with two different pictures: the import flattens
    them into one scene in world space, and two materials stay two geometries (merging them drops a picture)."""
    pieces = []
    for index, offset in enumerate((-2.0, 2.0)):
        part = trimesh.creation.box(extents=(0.6, 0.6, 0.6) if index else (0.5, 2.0, 0.5))
        part.apply_translation((offset, 0.0, 0.0))
        points = part.vertices[:, :2]
        uv = (points - points.min(0)) / (points.max(0) - points.min(0))
        image = Image.new("RGB", (8, 8), (220, 40, 40) if index == 0 else (40, 60, 220))
        image.putpixel((index, index), (255, 255, 255))  # the two pictures differ, so the key differs
        part.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.texture.SimpleMaterial(image=image))
        pieces.append(part)
    trimesh.Scene({"left": pieces[0], "right": pieces[1]}).export(path, file_type="glb")
    return path


def parts_glb(path):
    """One character made of three parts, all sharing the same texture: the import must hand the viewer and
    the rig page one geometry, not three, and keep the picture."""
    image = Image.new("RGB", (8, 8), (60, 200, 90))
    parts = []
    for index, name in enumerate(("torso", "arm", "leg")):
        part = trimesh.creation.box(extents=(0.6, 1.2, 0.4))
        part.apply_translation((0.9 * index, 0.0, 0.0))
        points = part.vertices[:, :2]
        uv = (points - points.min(0)) / (points.max(0) - points.min(0))
        part.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.texture.SimpleMaterial(image=image))
        parts.append(part)
    trimesh.Scene({name: part for name, part in zip(("torso", "arm", "leg"), parts)}).export(path, file_type="glb")
    return path


def upload(data):
    """Park the bytes where a posted upload lands (work/<id>/upload.glb) and hand back its id."""
    upload_id = "0123456789abcdef0123456789abcdef"
    folder = server.WORK / upload_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "upload.glb").write_bytes(data)
    return upload_id


def glb_json(path):
    """A GLB's JSON chunk, the same way solidify.py reads it."""
    data = Path(path).read_bytes()
    assert data[:4] == b"glTF", "the answer is not a glTF binary"
    length = struct.unpack_from("<I", data, 12)[0]
    return json.loads(data[20:20 + length])


def glb_faces(doc):
    """The triangles a GLB's JSON chunk describes: each primitive points at an index accessor, which knows
    how many indices it holds."""
    return sum(doc["accessors"][primitive["indices"]]["count"] // 3
               for mesh in doc["meshes"] for primitive in mesh["primitives"])


def extents(path):
    bounds = trimesh.load(path, force="mesh", process=False).bounds
    return bounds[1] - bounds[0], (bounds[0] + bounds[1]) / 2


def check(condition, note):
    print(f"ok  {note}")
    assert condition, note


# ---------------------------------------------------------------- the test

def main():
    tmp = Path(tempfile.mkdtemp(prefix="import-mesh-"))
    server.OUT, server.WORK = tmp / "out", tmp / "work"
    server.OUT.mkdir(parents=True), server.WORK.mkdir(parents=True)

    print("== (a) a textured GLB comes back with its texture and the frame's bounds")
    answer = server.import_mesh(upload(textured_glb(tmp / "in.glb").read_bytes()), "Hero.glb", "Hero", 0)
    run, file = answer["run"], answer["file"]
    check(run == "hero-import", f"the run is named after the model: {run}")
    check(file == server.IMPORT_FILE, f"the model file is the one the rig code reads: {file}")
    model = server.OUT / run / file
    check(model.is_file(), f"{model} was written")
    size, centre = extents(model)
    check(abs(size.max() - server.EXTENT) < 1e-6, f"the longest side is {server.EXTENT}, got {size.max()}")
    check(max(abs(centre)) < 1e-6, f"the bounds are centred on the origin, got {centre}")
    check(abs(size[1]) > abs(size[0]) > abs(size[2]), f"the proportions are kept: {size}")
    doc = glb_json(model)
    check(bool(doc.get("images")), "the GLB still carries its texture image")
    check(any("baseColorTexture" in (material.get("pbrMetallicRoughness") or {}) for material in doc.get("materials", [])),
          "the material still points at it")
    check(not (server.WORK / "0123456789abcdef0123456789abcdef").exists(), "the upload folder was cleaned up")

    print("== (b) the run reads like any other run")
    meta = json.loads((server.OUT / run / "meta.json").read_text())
    check(meta.get("status") == "done", f"meta status: {meta.get('status')}")
    check(meta.get("source") == "import", f"meta source: {meta.get('source')}")
    check(meta.get("seconds") == {}, f"meta seconds: {meta.get('seconds')}")
    check(meta.get("turn") == 0, f"meta turn: {meta.get('turn')}")
    described = server.describe_run(server.OUT / run)
    check(described["name"] == run and described["status"] == "done", f"describe_run: {described['name']} {described['status']}")
    check([item["file"] for item in described["versions"]] == [file], f"its versions: {described['versions']}")
    check(described["views"] == [] and described["sheet"] is None, "a run with no views and no sheet describes cleanly")
    check(described["created"] and described["seconds"] == {}, "it sorts by created and reports no step times")
    server.update_meta(server.OUT / run, status="done")  # rigged_glb / auto_rig read the file by these two names
    check(server.SAFE_NAME.match(run) and (server.OUT / run / file).is_file(),
          "auto_rig / rigged_glb / export_clips find the model at OUT/<run>/<file>")

    print("== (c) the facing turn is applied about +Y")
    data = nose_glb(tmp / "nose.glb").read_bytes()
    front = server.import_mesh(upload(data), "nose.glb", "nose front", 0)
    turned = server.import_mesh(upload(data), "nose.glb", "nose turned", 90)
    flat_front, _ = extents(server.OUT / front["run"] / front["file"])
    flat_turned, _ = extents(server.OUT / turned["run"] / turned["file"])
    check(flat_front[0] > flat_front[2], f"unturned, the nose points along X: {flat_front}")
    check(flat_turned[2] > flat_turned[0], f"turned 90°, it points along Z: {flat_turned}")
    check(abs(flat_turned.max() - server.EXTENT) < 1e-6, f"the turn keeps the frame: {flat_turned}")

    print("== (d) several nodes flatten to one scene in world space")
    answer = server.import_mesh(upload(two_node_glb(tmp / "two.glb").read_bytes()), "two.glb", "Two parts", 180)
    doc = glb_json(server.OUT / answer["run"] / answer["file"])
    check(len(doc["nodes"]) == 2, f"two materials stay two geometries: {doc['nodes']}")
    check(glb_faces(doc) == len(trimesh.load(tmp / "two.glb", force="mesh").faces),
          "every triangle came across")
    check(all("translation" not in node for node in doc["nodes"]), "no node transforms: they are baked into the vertices")
    check(len(doc.get("images", [])) == 2, f"both pictures came across: {doc.get('images')}")
    size, centre = extents(server.OUT / answer["run"] / answer["file"])
    check(abs(size.max() - server.EXTENT) < 1e-6 and max(abs(centre)) < 1e-6, f"and the frame is right: {size} {centre}")

    print("== (e) parts sharing one texture merge into the one model the viewer and the rig page read")
    answer = server.import_mesh(upload(parts_glb(tmp / "parts.glb").read_bytes()), "parts.glb", "Three parts", 0)
    model = server.OUT / answer["run"] / answer["file"]
    doc = glb_json(model)
    check(len(doc["nodes"]) == 1, f"one geometry holds the character: {doc['nodes']}")
    check(glb_faces(doc) == len(trimesh.load(tmp / "parts.glb", force="mesh").faces),
          "all three parts are in it")
    check(bool(doc.get("images")), "the shared texture is still in the file")
    check(doc["meshes"][0]["primitives"][0].get("indices") is not None, "the geometry is indexed, as the viewer counts on")
    check(len(trimesh.load(model, force="mesh", process=False).vertices) ==
          len(trimesh.load(tmp / "parts.glb", force="mesh").vertices), "no vertex was dropped by the merge")

    print("== (f) the plain refusals")
    empty = b"glTF" + struct.pack("<II", 2, 24) + struct.pack("<II", 4, 0x4E4F534A) + b"{}  "  # a valid GLB with nothing in it
    for name, payload, needle in (("a PNG is not a model", b"\x89PNG\r\n\x1a\n" + b"0" * 400, "glTF"),
                                  ("a model with no triangles", empty, "no triangles")):
        try:
            server.import_mesh(upload(payload), "x.glb", "x", 0)
            raise AssertionError(f"{name} was accepted")
        except server.UserError as error:
            check(needle in str(error), f"{name}: {error}")
    try:
        server.import_mesh(upload(textured_glb(tmp / "in.glb").read_bytes()), "x.glb", "x", 45)
        raise AssertionError("a 45° turn was accepted")
    except server.UserError as error:
        check("0, 90, 180, or 270" in str(error), f"a turn off the four settings: {error}")

    print("== (g) a second import of the same name makes its own run")
    again = server.import_mesh(upload(textured_glb(tmp / "in.glb").read_bytes()), "Hero.glb", "Hero", 0)
    check(again["run"] == "hero-import-2", f"the run name stays unique: {again['run']}")
    check((server.OUT / again["run"] / again["file"]).is_file(), "the second run has its own model")

    print("== IMPORT-MESH OK")


if __name__ == "__main__":
    main()
