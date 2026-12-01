#!/usr/bin/env python
"""How well a shape agrees with each view it was built from. Usage: shape_fit.py SHAPE.glb VIEWS_DIR [--json OUT.json]

Renders the shape's outline from the front, back and both sides (orthographic, framed the way the shape model frames
a view: cropped to its bounds and scaled to fill) and compares it with that view's outline. 1.0 means the shape's
outline is exactly the drawn one. A view that drifted from the others pulls the shape somewhere in between, so it
scores low, and so do the views it disagreed with.
"""
import argparse, json
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image
from scipy import ndimage

from view_drift import BORDER, ORDER, SIZE, as_model_sees, iou

# Image x and y for each view, in the shape's axes (it faces +z, up is +y). Left = the character faces image-left.
AXES = {"front": (np.array([1, 0, 0]), False), "back": (np.array([-1, 0, 0]), False),
        "right": (np.array([0, 0, 1]), False), "left": (np.array([0, 0, -1]), False)}


def outline(points, across):
    x, y = points @ across, -points[:, 1]
    lo = np.array([x.min(), y.min()]); span = np.array([x.max() - x.min(), y.max() - y.min()])
    scale = int(SIZE * (1 - BORDER)) / span.max()
    px = ((np.c_[x, y] - lo) * scale + (SIZE - span * scale) / 2).astype(int).clip(0, SIZE - 1)
    mask = np.zeros((SIZE, SIZE), bool)
    mask[px[:, 1], px[:, 0]] = True
    mask = ndimage.binary_closing(mask, iterations=2)
    return ndimage.binary_fill_holes(mask)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape"); parser.add_argument("views", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--debug", type=Path, help="save each view's outline against the shape's: red view only, blue shape only")
    args = parser.parse_args()
    mesh = trimesh.load(args.shape, force="mesh")
    points = mesh.sample(3000000, seed=0) if "seed" in trimesh.sample.sample_surface.__code__.co_varnames else mesh.sample(3000000)
    report = {}
    tiles = []
    for name in ORDER:
        path = args.views / f"{name}.png"
        if not path.exists():
            continue
        _, drawn = as_model_sees(path)
        across, _ = AXES[name]
        shape = outline(points, across)
        score = iou(drawn, shape)
        flipped = iou(drawn, shape[:, ::-1])
        if flipped > score:     # a sheet whose left/right naming is the other way round
            shape, score = shape[:, ::-1], flipped
        report[name] = round(score, 3)
        # the same after the best small shift (up to 8 % of the frame): a low score that recovers here is placement, not shape
        best = max(iou(drawn, np.roll(np.roll(shape, dy, 0), dx, 1)) for dx in range(-40, 41, 2) for dy in range(-12, 13, 2))
        report[f"{name}_shifted"] = round(best, 3)
        if args.debug:
            tile = np.full((SIZE, SIZE, 3), 255, np.uint8)
            tile[drawn & shape] = 150; tile[drawn & ~shape] = (220, 30, 30); tile[shape & ~drawn] = (30, 60, 220)
            tiles.append(tile)
    report["mean"] = round(float(np.mean([report[n] for n in ORDER if n in report])), 3)
    report["mean_shifted"] = round(float(np.mean([report[f"{n}_shifted"] for n in ORDER if n in report])), 3)
    if args.debug:
        Image.fromarray(np.concatenate(tiles, 1)).save(args.debug)
    text = json.dumps(report)
    print(text)
    if args.json:
        args.json.write_text(text)


if __name__ == "__main__":
    main()
