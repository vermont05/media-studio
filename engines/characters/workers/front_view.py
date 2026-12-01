#!/usr/bin/env python
"""An orthographic front picture of a model (camera on +z looking down -z, y up) to place rig markers on.

  front_view.py MODEL.glb OUT.png [--size 1024]

Writes OUT.png and OUT.json: {"width", "height", "x0", "y1", "scale"}; a pixel (px, py) is the model point
x = x0 + px * scale, y = y1 - py * scale. Also "suggest": marker positions in model x, y — from the run's auto-rig
joints when a *.joints.json sits next to the model, else from the body's proportions.
Draws every vertex front-most-wins (a point splat with a depth test), coloured from the texture and shaded by its normal.
Run with ~/src/mia-env/bin/python or the Hunyuan venv (trimesh, numpy, Pillow).
"""
import argparse, json
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageFilter

PAD = 0.04


def vertex_colours(mesh):
    try:
        colours = mesh.visual.to_color().vertex_colors[:, :3].astype(np.float32)
        if len(colours) == len(mesh.vertices):
            return colours
    except Exception:
        pass
    return np.full((len(mesh.vertices), 3), 200, np.float32)


def suggest(model_path, bounds):
    lo, hi = bounds
    h, w, cx = hi[1] - lo[1], hi[0] - lo[0], (lo[0] + hi[0]) / 2
    guess = {"chin": [cx, lo[1] + 0.86 * h], "groin": [cx, lo[1] + 0.50 * h],
             "LeftElbow": [cx + 0.22 * w, lo[1] + 0.70 * h], "RightElbow": [cx - 0.22 * w, lo[1] + 0.70 * h],
             "LeftWrist": [cx + 0.40 * w, lo[1] + 0.62 * h], "RightWrist": [cx - 0.40 * w, lo[1] + 0.62 * h],
             "LeftKnee": [cx + 0.08 * w, lo[1] + 0.27 * h], "RightKnee": [cx - 0.08 * w, lo[1] + 0.27 * h]}
    joints = Path(model_path).with_suffix(".joints.json")
    if joints.is_file():
        try:
            data = json.loads(joints.read_text())
            if data.get("source") == "markers" and data.get("markers"):
                return data["markers"]
            j = data["joints"]
            xy = lambda name, end: j[name][end][:2]
            guess = {"chin": [j["Head"]["head"][0], j["Head"]["head"][1]], "groin": [j["Hips"]["head"][0], j["Hips"]["head"][1] - 0.04 * h],
                     "LeftElbow": xy("LeftForeArm", "head"), "RightElbow": xy("RightForeArm", "head"),
                     "LeftWrist": xy("LeftHand", "head"), "RightWrist": xy("RightHand", "head"),
                     "LeftKnee": xy("LeftLeg", "head"), "RightKnee": xy("RightLeg", "head")}
        except (KeyError, ValueError):
            pass
    return {k: [float(v[0]), float(v[1])] for k, v in guess.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model"); ap.add_argument("out"); ap.add_argument("--size", type=int, default=1024)
    a = ap.parse_args()
    mesh = trimesh.load(a.model, force="mesh", process=False)
    V = np.asarray(mesh.vertices)
    lo, hi = V.min(0), V.max(0)
    span = max(hi[0] - lo[0], hi[1] - lo[1]) * (1 + 2 * PAD)
    scale = span / a.size
    width = int(np.ceil((hi[0] - lo[0]) * (1 + 2 * PAD) / scale)); height = int(np.ceil((hi[1] - lo[1]) * (1 + 2 * PAD) / scale))
    x0 = lo[0] - (hi[0] - lo[0]) * PAD; y1 = hi[1] + (hi[1] - lo[1]) * PAD
    # dense points: the vertices plus surface samples, so big flat triangles still fill their pixels
    pts, faces = trimesh.sample.sample_surface(mesh, min(4_000_000, int(mesh.area / scale ** 2 * 3)))
    bary = trimesh.triangles.points_to_barycentric(mesh.triangles[faces], pts)
    col_v = vertex_colours(mesh)
    cols = np.einsum("ij,ijk->ik", bary, col_v[mesh.faces[faces]])
    normals = mesh.face_normals[faces]
    shade = 0.45 + 0.55 * np.clip(normals[:, 2] * 0.8 + normals[:, 1] * 0.3, 0, 1)
    cols = cols * shade[:, None]
    px = np.clip(((pts[:, 0] - x0) / scale).astype(int), 0, width - 1)
    py = np.clip(((y1 - pts[:, 1]) / scale).astype(int), 0, height - 1)
    order = np.argsort(pts[:, 2])            # back to front: the front-most write wins
    img = np.full((height, width, 3), 245, np.float32)
    img[py[order], px[order]] = cols[order]
    picture = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).filter(ImageFilter.MedianFilter(3))
    picture.save(a.out)
    info = {"width": width, "height": height, "x0": float(x0), "y1": float(y1), "scale": float(scale),
            "bounds": [lo.tolist(), hi.tolist()], "suggest": suggest(a.model, (lo, hi))}
    Path(a.out).with_suffix(".json").write_text(json.dumps(info))
    print(json.dumps({k: info[k] for k in ("width", "height")}))


if __name__ == "__main__":
    main()
