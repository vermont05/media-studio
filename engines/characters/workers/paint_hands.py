#!/usr/bin/env python
"""Clean up the paint on replaced hands. Usage: paint_hands.py TEXTURED.glb JOINTS.json OUT.glb

The texture step projects the drawing onto every surface, so lines drawn on the original (mitten-like) hands, and bits of
whatever was behind them in the drawing, land on the new fingers as dark or off-colour marks. For each hand this reads the
forearm's skin colour in a ring just above the hand's wrist, round the arm (trimmed medians, so a wristband or sleeve
drops out), and paints the hand with it, each side continuing the forearm's colour on that side, fading in from the
wrist; lighting gives the fingers their shading. Only the hand's own surface past the wrist is touched, so the
wristband, sleeves, hips and thighs keep their paint.
"""
import argparse, json

import numpy as np, trimesh
from scipy import ndimage
from PIL import Image, ImageDraw, ImageFilter


FADE = 0.3   # the clean-up fades in over this fraction of the hand's reach, starting at the wrist
BINS = 24     # angle bins round the forearm for the skin colour
SIDE_FAR, SIDE_MAX = 45.0, 25.0   # a side's skin counts within this colour distance of the tone, and differs from it by at most this
FAR = 90.0   # colour distance (RGB) beyond which a texel is not counted as skin when measuring the tone


def trimmed(c, start=None):
    """A median colour that ignores outliers (lines, a wristband): re-taken over the colours near the last estimate."""
    tone = np.median(c, axis=0) if start is None else start
    for _ in range(4):
        close = c[np.linalg.norm(c - tone, axis=1) < FAR]
        if len(close) > 8:
            tone = np.median(close, axis=0)
    return tone


def hand_vertices(mesh, verts, wrist, knuckle, start=0.0):
    """Vertices of the hand: the connected patch of surface past the wrist that holds the knuckles. Other surface past
    the wrist's plane (a hip or thigh beside a hanging hand) is not joined to it, so it is left alone."""
    axis = (knuckle - wrist) / np.linalg.norm(knuckle - wrist); length = np.linalg.norm(knuckle - wrist)
    centre = verts[mesh.faces].mean(axis=1)
    keep = ((centre - wrist) @ axis > start - 0.05 * length) & (np.linalg.norm(centre - wrist, axis=1) < 4 * length)
    idx = np.where(keep)[0]
    # Textured meshes split vertices along UV seams; join them by position so the surface stays connected across seams.
    _, same = np.unique(np.round(verts / (1e-3 * length)).astype(np.int64), axis=0, return_inverse=True)
    adj = trimesh.Trimesh(np.zeros((same.max() + 1, 3)), same.reshape(-1)[mesh.faces], process=False).face_adjacency
    adj = adj[keep[adj[:, 0]] & keep[adj[:, 1]]]
    parts = trimesh.graph.connected_components(adj, nodes=idx, min_len=1)
    seed = idx[np.argmin(np.linalg.norm(centre[idx] - knuckle, axis=1))]
    part = next(p for p in parts if seed in set(p))
    out = np.zeros(len(verts), bool); out[mesh.faces[part].ravel()] = True
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("textured"); parser.add_argument("joints"); parser.add_argument("output")
    parser.add_argument("--hands", help="the hands.npz saved by hands_template.py --source mano: start at the new hand's own wrist")
    args = parser.parse_args()

    scene = trimesh.load(args.textured, process=False)
    geom_name, mesh = next(iter(scene.geometry.items()))
    joints = json.load(open(args.joints))["joints"]
    mat = mesh.visual.material
    tex = (mat.baseColorTexture if hasattr(mat, "baseColorTexture") else mat.image).convert("RGB")
    W, H = tex.size
    pix = np.c_[mesh.visual.uv[:, 0] * (W - 1), (1 - mesh.visual.uv[:, 1]) * (H - 1)]
    img = np.array(tex).astype(np.float32)
    verts = trimesh.transform_points(mesh.vertices, scene.graph.get(geom_name)[0]) if geom_name in scene.graph.nodes else mesh.vertices

    report = {}
    for side in ("Left", "Right"):
        wrist = np.array(joints[f"{side}Hand"]["head"]); knuckle = np.array(joints[f"{side}HandMiddle1"]["head"])
        # Measure along the forearm, which is how the new hand is lined up.
        axis = wrist - np.array(joints[f"{side}ForeArm"]["head"]); axis /= np.linalg.norm(axis)
        t = (verts - wrist) @ axis
        start = float((np.load(args.hands)[f"{side}_joints"][0] - wrist) @ axis) if args.hands else 0.0
        own = hand_vertices(mesh, verts, wrist, knuckle, start)
        reach = float(t[own].max())
        a = np.clip((t - start) / (FADE * reach), 0, 1); a = a * a * (3 - 2 * a); a[~own] = 0     # 0 up to the wrist, 1 past it
        faces = np.where(a[mesh.faces].max(axis=1) > 0)[0]
        # Each spot's angle around the forearm, so the hand can continue the forearm's colour on the same side (the skin
        # is not one flat colour all round: the drawing's shading makes one side darker).
        e1 = np.cross(axis, [0.0, 0.0, 1.0] if abs(axis[2]) < 0.9 else [1.0, 0.0, 0.0]); e1 /= np.linalg.norm(e1)
        e2 = np.cross(axis, e1)
        rel = verts - wrist - np.outer(t, axis)
        angle = np.arctan2(rel @ e2, rel @ e1)
        r = np.linalg.norm(rel, axis=1)
        fore = (t > start - 0.25 * reach) & (t < start - 0.02 * reach) & (r < 0.5 * reach) & ~own   # a ring just above where the paint starts
        p = np.round(pix[fore]).astype(int)
        fore_c = img[np.clip(p[:, 1], 0, H - 1), np.clip(p[:, 0], 0, W - 1)]
        hand_tone = trimmed(img[np.round(pix[own & (a > 0.99)]).astype(int)[:, 1], np.round(pix[own & (a > 0.99)]).astype(int)[:, 0]])
        tone = trimmed(fore_c, hand_tone) if len(fore_c) > 20 else hand_tone
        # The ring's colour in angle bins (trimmed medians that drop a wristband, sleeve or line), smoothed round the arm.
        bins = np.floor((angle + np.pi) / (2 * np.pi) * BINS).astype(int) % BINS
        ring = np.tile(tone, (BINS, 1)).astype(np.float64)
        for b in range(BINS):
            near = np.isin(bins[fore], [(b - 1) % BINS, b, (b + 1) % BINS])
            c = fore_c[near]
            c = c[np.linalg.norm(c - tone, axis=1) < SIDE_FAR]               # skin only: a wristband or sleeve drops out
            if len(c) > 8:
                ring[b] = tone + np.clip(np.median(c, axis=0) - tone, -SIDE_MAX, SIDE_MAX)
        colour = ring[bins]                                                                # per vertex
        # Paint each hand face with its vertices' colours, fading in from the hand's wrist.
        layer = Image.new("F", (W, H), 0.0); d = ImageDraw.Draw(layer)
        rgb = [Image.new("F", (W, H), 0.0) for _ in range(3)]; drgb = [ImageDraw.Draw(x) for x in rgb]
        for f in faces:
            poly = [tuple(pix[v]) for v in mesh.faces[f]]
            d.polygon(poly, fill=float(a[mesh.faces[f]].mean()))
            c = colour[mesh.faces[f]].mean(axis=0)
            for k in range(3):
                drgb[k].polygon(poly, fill=float(c[k]))
        covered = np.array(layer) > 0
        weight = np.array(layer.filter(ImageFilter.MaxFilter(5)))                          # cover UV seam edges too
        paint = np.stack([np.array(x) for x in rgb], axis=-1)
        idx = ndimage.distance_transform_edt(~covered, return_distances=False, return_indices=True)
        paint = paint[idx[0], idx[1]]                                                       # spread colour over that edge too
        img = img * (1 - weight[..., None]) + paint * weight[..., None]
        report[side] = dict(faces=int(len(faces)), tone=[int(x) for x in tone], hand_paint=[int(x) for x in hand_tone],
                            forearm_samples=int(fore.sum()), ring_spread=int(np.ptp(ring.mean(axis=1))))
    out_tex = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
    if hasattr(mat, "baseColorTexture"):
        mat.baseColorTexture = out_tex
    else:
        mat.image = out_tex
    scene.export(args.output)
    print(json.dumps(report))


if __name__ == "__main__":
    main()
