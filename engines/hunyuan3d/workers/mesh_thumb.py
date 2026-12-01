#!/usr/bin/env python3
"""Render a GLB to a PNG thumbnail on the CPU: no OpenGL needed (the boxes have none).

usage: mesh_thumb.py in.glb out.png [--size 384] [--yaw 35] [--pitch 12] [--views out-views.png]

Painter's algorithm: every triangle is filled with PIL in back-to-front order, coloured by its texture
(sampled at the triangle's UV centroid), vertex colours or material colour, and lit by a key light plus
ambient. Drawn at 2x and downscaled for anti-aliasing. Needs trimesh + numpy + PIL (the Hunyuan3D venv has them).
"""
import argparse
import sys
import time

import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageFilter

CLAY = np.array([190, 190, 196], dtype=np.float32)
LIGHT = np.array([-0.45, 0.55, 0.70])  # from the upper left, toward the viewer
LIGHT = LIGHT / np.linalg.norm(LIGHT)


def face_colours(mesh):
    """One RGB colour per face: texture at the UV centroid, else vertex colours, else material colour, else clay."""
    faces = mesh.faces
    visual = mesh.visual
    try:
        if getattr(visual, "kind", None) == "texture" and visual.uv is not None and len(visual.uv) == len(mesh.vertices):
            material = visual.material
            image = getattr(material, "baseColorTexture", None) or getattr(material, "image", None)
            factor = np.array(getattr(material, "baseColorFactor", None) if getattr(material, "baseColorFactor", None) is not None else [255, 255, 255, 255], dtype=np.float32)
            if factor.max() <= 1.0:
                factor = factor * 255.0
            if image is not None:
                texture = np.asarray(image.convert("RGB"), dtype=np.float32)
                h, w = texture.shape[:2]
                uv = visual.uv[faces].mean(axis=1)
                x = np.clip((uv[:, 0] % 1.0) * (w - 1), 0, w - 1).astype(int)
                y = np.clip((1.0 - (uv[:, 1] % 1.0)) * (h - 1), 0, h - 1).astype(int)
                return texture[y, x] * (factor[:3] / 255.0)
            return np.tile(factor[:3], (len(faces), 1))
        colours = visual.to_color().vertex_colors if getattr(visual, "kind", None) != "vertex" else visual.vertex_colors
        if colours is not None and len(colours) == len(mesh.vertices):
            return np.asarray(colours, dtype=np.float32)[faces][:, :, :3].mean(axis=1)
        if getattr(visual, "face_colors", None) is not None and len(visual.face_colors) == len(faces):
            return np.asarray(visual.face_colors, dtype=np.float32)[:, :3]
    except Exception:
        pass
    return np.tile(CLAY, (len(faces), 1))


def load(path):
    """All meshes of the GLB in world space: (vertices, faces, colours) concatenated."""
    scene = trimesh.load(path, force="scene")
    verts, faces, colours, offset = [], [], [], 0
    for mesh in scene.dump(concatenate=False):
        if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
            continue
        verts.append(np.asarray(mesh.vertices, dtype=np.float64))
        faces.append(np.asarray(mesh.faces) + offset)
        colours.append(face_colours(mesh))
        offset += len(mesh.vertices)
    if not verts:
        raise SystemExit("no triangles in this file")
    return np.concatenate(verts), np.concatenate(faces), np.concatenate(colours)


def rotation(yaw, pitch):
    y, p = np.radians(yaw), np.radians(pitch)
    ry = np.array([[np.cos(y), 0, np.sin(y)], [0, 1, 0], [-np.sin(y), 0, np.cos(y)]])
    rx = np.array([[1, 0, 0], [0, np.cos(p), -np.sin(p)], [0, np.sin(p), np.cos(p)]])
    return rx @ ry


def render(verts, faces, colours, size=384, yaw=35.0, pitch=12.0, fill=0.86):
    """RGBA image of the mesh, turned by yaw/pitch, filling `fill` of the frame."""
    ss = size * 2
    centre = (verts.min(axis=0) + verts.max(axis=0)) / 2
    v = (verts - centre) @ rotation(yaw, pitch).T
    span = max(v[:, 0].max() - v[:, 0].min(), v[:, 1].max() - v[:, 1].min()) or 1.0
    scale = ss * fill / span
    mid = np.array([(v[:, 0].max() + v[:, 0].min()) / 2, (v[:, 1].max() + v[:, 1].min()) / 2])
    sx = (v[:, 0] - mid[0]) * scale + ss / 2
    sy = ss / 2 - (v[:, 1] - mid[1]) * scale
    tri = v[faces]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    keep = lengths > 0
    normals[keep] /= lengths[keep, None]
    facing = normals[:, 2] > 0                      # toward the camera (+z); the rest are hidden backs
    if facing.sum() < 0.2 * len(faces):             # inverted winding in this file: flip instead of losing it all
        normals, facing = -normals, normals[:, 2] < 0
    idx = np.nonzero(facing & keep)[0]
    depth = tri[idx, :, 2].mean(axis=1)
    idx = idx[np.argsort(depth)]                    # far to near
    light = np.clip(normals[idx] @ LIGHT, 0, 1)
    rim = np.clip(1 - normals[idx, 2], 0, 1) ** 3 * 0.25
    shade = 0.42 + 0.68 * light + rim
    rgb = np.clip(colours[idx] * shade[:, None], 0, 255).astype(np.uint8)
    xs, ys = sx[faces[idx]], sy[faces[idx]]
    image = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    for k in range(len(idx)):
        colour = tuple(rgb[k]) + (255,)
        draw.polygon([(xs[k, 0], ys[k, 0]), (xs[k, 1], ys[k, 1]), (xs[k, 2], ys[k, 2])], fill=colour, outline=colour)
    # a soft ground shadow under the model
    shadow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    bottom = min(ss - 4, sy.max() + ss * 0.01)
    width = (sx.max() - sx.min()) * 0.45
    ImageDraw.Draw(shadow).ellipse([ss / 2 - width, bottom - ss * 0.025, ss / 2 + width, bottom + ss * 0.025], fill=(0, 0, 0, 70))
    shadow = shadow.filter(ImageFilter.GaussianBlur(ss * 0.015))
    out = Image.alpha_composite(shadow, image)
    return out.resize((size, size), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("glb")
    ap.add_argument("out")
    ap.add_argument("--size", type=int, default=384)
    ap.add_argument("--yaw", type=float, default=35.0)
    ap.add_argument("--pitch", type=float, default=12.0)
    ap.add_argument("--views", help="also write a front/left/back/right strip here")
    a = ap.parse_args()
    started = time.time()
    verts, faces, colours = load(a.glb)
    render(verts, faces, colours, a.size, a.yaw, a.pitch).save(a.out)
    if a.views:
        strip = Image.new("RGBA", (a.size * 4, a.size), (0, 0, 0, 0))
        for i, yaw in enumerate((0, 90, 180, 270)):
            strip.paste(render(verts, faces, colours, a.size, yaw, 8.0), (i * a.size, 0))
        strip.save(a.views)
    print(f"rendered {len(faces)} faces in {time.time() - started:.1f}s -> {a.out}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
