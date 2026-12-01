#!/usr/bin/env python
"""Turn a Pixal3D mesh into one closed surface in the frame the rest of the pipeline uses, and back again.

  solidify.py in RAW.glb SHAPE.glb [--faces N]   Pixal3D's frame -> the pipeline's: one closed surface, scaled and centred
                                                  like a Hunyuan3D shape (largest side 1.99, bounds centred on the origin).
                                                  Writes SHAPE.json with the transform and Pixal3D's camera.
  solidify.py out MESH.glb SHAPE.json OUT.glb    the pipeline's frame -> Pixal3D's, with Pixal3D's camera in the GLB, so
                                                  SUPRA-Tex paints it pixel-aligned with the picture.
  solidify.py back TEXTURED.glb SHAPE.json OUT.glb  Pixal3D's frame -> the pipeline's, keeping the texture.

  --flip (with in): the model comes from native Pixal3D, whose frame faces -Z; it is turned half way round first (saved in
  SHAPE.json as flip; out and back apply it too).
  --face-front (with in): the picture was not a front view (an A-pose kept in the drawing's perspective), so the character
  is also turned about the vertical axis to face the front (+Z), as the hands and the rig expect. The turn is saved in
  SHAPE.json as yaw_degrees; out undoes it (SUPRA-Tex paints in the picture's camera) and back applies it again.
  --yaw N (with in): the same turn, taken as known instead of measured — for a picture drawn at an angle that was asked
  for (pose_views.py --layout threequarter). Given after --flip, like the measurement is; yaw_degrees records it.

Pixal3D builds overlapping parts (a boot, a hand, a wristband) as separate closed shells, and its main surface has small
gaps, so the mesh is neither one piece nor closed. Rigging tolerates that; the hand replacement and the checks don't.
This takes the union of everything on a fine grid (gaps narrower than two cells close) and rebuilds the surface.
Run with the Hunyuan3D venv (FaceReducer).
"""
import argparse, json, struct
from pathlib import Path

import numpy as np
import trimesh
from scipy import ndimage
from skimage import measure

EXTENT = 1.99
PITCH = 0.004        # grid cell, in the pipeline's frame (about 0.2 % of the height)
CAMERA_KEY = "wangp_object_camera"


def read_extras(path):
    data = Path(path).read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    return doc.get("asset", {}).get("extras", {}) or {}


def write_extras(path, extras):
    """Set asset.extras in a GLB in place (the JSON chunk is rewritten, padded to 4 bytes)."""
    data = Path(path).read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    doc.setdefault("asset", {"version": "2.0"})["extras"] = extras
    chunk = json.dumps(doc, separators=(",", ":")).encode()
    chunk += b" " * (-len(chunk) % 4)
    rest = data[20 + length:]
    out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(chunk) + len(rest)) + struct.pack("<II", len(chunk), 0x4E4F534A) + chunk + rest
    Path(path).write_bytes(out)


SEALED_WITH = {"iterations": None}   # how hard the last solid() had to seal, for the report


def solid(mesh, pitch):
    """The union of all the mesh's shells as one closed surface, rebuilt on a grid of this pitch."""
    lo = mesh.bounds[0] - 4 * pitch
    shape = np.ceil((mesh.bounds[1] + 4 * pitch - lo) / pitch).astype(int) + 1
    surface = np.zeros(shape, bool)
    points, _ = trimesh.sample.sample_surface_even(mesh, int(mesh.area / (pitch * pitch) * 6))
    points = np.r_[points, mesh.vertices]
    c = np.round((points - lo) / pitch).astype(int)
    surface[tuple(c.T)] = True
    # Close gaps narrower than ~2*iterations cells. Some meshes (a three-quarter Mewtwo: thin tail, 93 parts) keep a gap at 2, the
    # fill then finds no inside and the result is a holey shell (0.6 % of the volume): seal harder until the inside fills.
    for iterations in (2, 3, 4, 6):
        sealed = ndimage.binary_closing(surface, iterations=iterations)
        inside = ndimage.binary_fill_holes(sealed)
        if inside.sum() > 1.5 * sealed.sum():   # a filled body holds far more cells than its skin
            break
    SEALED_WITH["iterations"] = iterations
    inside = ndimage.binary_opening(inside, iterations=1) | surface & inside      # trims the closing's skin, keeps thin parts
    labels, n = ndimage.label(inside)
    if n > 1:
        inside = labels == (np.argmax(np.bincount(labels.ravel())[1:]) + 1)
    field = ndimage.gaussian_filter(inside.astype(np.float32), 0.8)
    verts, faces, _, _ = measure.marching_cubes(field, 0.5)
    result = trimesh.Trimesh(verts * pitch + lo, faces[:, ::-1], process=True)
    if result.volume < 0:
        result.invert()
    trimesh.smoothing.filter_taubin(result, iterations=4)
    return result


def facing_yaw(mesh):
    """Degrees to turn an A-pose figure about +Y so it faces +Z. The arms held out make the shoulder line the widest
    horizontal direction of the upper body; the figure faces across it, on the side toward the camera (+Z), since the
    picture showed its front or a three-quarter view of it."""
    points = mesh.sample(30000)
    low, high = mesh.bounds[0, 1], mesh.bounds[1, 1]
    band = points[(points[:, 1] > low + 0.45 * (high - low)) & (points[:, 1] < low + 0.85 * (high - low))]   # shoulders and arms
    flat = band[:, [0, 2]] - band[:, [0, 2]].mean(0)
    values, vectors = np.linalg.eigh(np.cov(flat.T))
    shoulder = vectors[:, int(np.argmax(values))]           # (x, z)
    facing = np.array([-shoulder[1], shoulder[0]])
    if facing[1] < 0:
        facing = -facing
    return float(np.degrees(np.arctan2(facing[0], facing[1]))), float(values.max() / max(values.min(), 1e-12))


def yaw_matrix(degrees):
    """4x4 rotation about +Y by -degrees: a figure facing `degrees` from +Z (toward +X) ends up facing +Z."""
    t = np.radians(-degrees)
    m = np.eye(4)
    m[0, 0], m[0, 2], m[2, 0], m[2, 2] = np.cos(t), np.sin(t), -np.sin(t), np.cos(t)
    return m


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("in"); a.add_argument("raw"); a.add_argument("shape"); a.add_argument("--faces", type=int, default=400000); a.add_argument("--face-front", action="store_true"); a.add_argument("--flip", action="store_true")
    a.add_argument("--yaw", type=float, default=None, help="the turn to apply, in degrees from +Z, instead of measuring it (a picture drawn at a known angle)")
    b = sub.add_parser("out"); b.add_argument("mesh"); b.add_argument("info"); b.add_argument("output")
    c = sub.add_parser("back"); c.add_argument("textured"); c.add_argument("info"); c.add_argument("output")
    args = parser.parse_args()

    if args.cmd == "in":
        raw = trimesh.load(args.raw, force="mesh")
        # geometry only: native Pixal3D's model is textured and ~25,000 pieces, and splitting a textured mesh copies the
        # texture into every piece (27 GB, the OOM killer); the closed surface needs no texture
        raw = trimesh.Trimesh(raw.vertices, raw.faces, process=False)
        if args.flip:   # native Pixal3D's frame faces -Z: half a turn so the figure faces +Z before anything is measured
            raw.apply_transform(yaw_matrix(180))
        yaw, spread = 0.0, None
        if args.yaw is not None:
            yaw = float(args.yaw)   # a picture drawn at a known angle (pose_views.py --layout threequarter asks for one):
            # turn by the angle that was asked for, after any flip, instead of measuring the shoulder line
        elif args.face_front:
            yaw, spread = facing_yaw(raw)   # measured here (after any flip), applied to the finished surface below
        centre = raw.bounds.mean(0)
        scale = EXTENT / float((raw.bounds[1] - raw.bounds[0]).max())
        raw.apply_translation(-centre); raw.apply_scale(scale)
        pieces = int(raw.body_count)
        mesh = solid(raw, PITCH)
        if args.faces and len(mesh.faces) > args.faces:
            from hy3dgen.shapegen import FaceReducer
            mesh = FaceReducer()(mesh, max_facenum=args.faces)
        mesh = max(mesh.split(only_watertight=False), key=lambda m: len(m.faces))   # a speck the simplifier cut loose
        if yaw:
            # turn the closed surface, not the raw parts: turned before the union, a three-quarter Mewtwo's gaps no longer
            # sealed on the grid (watertight false, 0.6 % of the volume); turning a closed mesh keeps it closed
            mesh.apply_transform(yaw_matrix(yaw))
        mesh.export(args.shape)
        info = dict(centre=centre.tolist(), scale=scale, camera=read_extras(args.raw).get(CAMERA_KEY), yaw_degrees=round(yaw, 2), flip=bool(args.flip))
        Path(args.shape).with_suffix(".json").write_text(json.dumps(info))
        print(json.dumps(dict(pieces_before=pieces, watertight=bool(mesh.is_watertight), pieces=int(mesh.body_count), faces=len(mesh.faces),
                              volume_vs_raw=round(float(mesh.volume / max(raw.convex_hull.volume, 1e-9)), 3), camera=info["camera"] is not None,
                              yaw_degrees=round(yaw, 2), sealing=SEALED_WITH["iterations"], shoulder_spread=None if spread is None else round(spread, 1))))
    else:
        info = json.loads(Path(args.info).read_text())
        scene = trimesh.load(args.mesh if args.cmd == "out" else args.textured, process=False)
        T = np.eye(4)
        turn = yaw_matrix(info.get("yaw_degrees", 0.0))   # identity for a front picture
        flip = yaw_matrix(180) if info.get("flip") else np.eye(4)   # native Pixal3D: its frame faces -Z
        if args.cmd == "out":
            T[:3, :3] /= info["scale"]; T[:3, 3] = info["centre"]
            T = flip.T @ T @ turn.T   # undo the turn, then the centring and scaling, then the flip: back into the picture's camera
        else:
            T[:3, :3] *= info["scale"]; T[:3, 3] = -np.array(info["centre"]) * info["scale"]
            T = turn @ T @ flip       # flip, centre and scale as `in` did, then turn to face the front
        # Bake the transform into the vertices (not a node transform): later steps read the vertices as they are.
        meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
        for m in meshes:
            m.apply_transform(T)
        # include_normals: Pixal3D's GLB carries none, and a model without normals draws black under any material
        # but the loader's own flat-shaded one (the Preview's Toon/Clay/Normals looks). The rig step used to add them
        # when it re-saved the file; now that rigging is optional, the file must carry them from the start.
        trimesh.Scene(meshes).export(args.output, include_normals=True)
        if args.cmd == "out" and info.get("camera"):
            write_extras(args.output, {CAMERA_KEY: info["camera"]})
        print(json.dumps(dict(camera=bool(info.get("camera")) and args.cmd == "out")))


if __name__ == "__main__":
    main()
