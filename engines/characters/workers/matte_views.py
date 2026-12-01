#!/usr/bin/env python
"""Cut the re-posed images from pose_views.py into the transparent view files the shape and paint steps read.

Run with the Hunyuan3D-2 venv. POSE_DIR holds frontback.png, left.png and right.png; VIEWS_DIR receives front.png, back.png, left.png and right.png.
"""
import argparse
from pathlib import Path

import numpy as np
from PIL import Image
from rembg import new_session, remove

from slice_sheet import clean_matte


def split_column(image):
    """The emptiest column in the middle of the canvas, so a hand reaching past the center stays with its figure."""
    ink = (np.array(image.convert("L")) < 244).sum(axis=0)
    low, high = int(image.width * 0.35), int(image.width * 0.65)
    return low + int(np.argmin(ink[low:high]))


def split_columns(image, slots):
    """For the four-view canvas: the emptiest column near each boundary between slots (slot widths in canvas pixels at
    pose_views.HEIGHT tall), so arms and hands reaching across a boundary stay with their figure."""
    ink = (np.array(image.convert("L")) < 244).sum(axis=0)
    scale = image.width / sum(slots)
    cuts, x = [0], 0
    for width in slots[:-1]:
        x += width
        low, high = int((x - 0.25 * width) * scale), int((x + 0.25 * width) * scale)
        cuts.append(low + int(np.argmin(ink[low:high])))
    return cuts + [image.width]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pose_dir", type=Path)
    parser.add_argument("views_dir", type=Path)
    parser.add_argument("--rembg-model", default="birefnet-general")
    args = parser.parse_args()

    session = new_session(args.rembg_model)
    if (args.pose_dir / "front.png").exists() and not (args.pose_dir / "four.png").exists() and not (args.pose_dir / "frontback.png").exists():
        parts = {"front": Image.open(args.pose_dir / "front.png").convert("RGB")}   # one view, for Pixal3D
    elif (args.pose_dir / "four.png").exists():
        from pose_views import FOUR_SLOTS
        canvas = Image.open(args.pose_dir / "four.png").convert("RGB")
        cuts = split_columns(canvas, list(FOUR_SLOTS.values()))
        parts = {name: canvas.crop((cuts[i], 0, cuts[i + 1], canvas.height)) for i, name in enumerate(FOUR_SLOTS)}
    else:
        canvas = Image.open(args.pose_dir / "frontback.png").convert("RGB")
        column = split_column(canvas)
        parts = {"front": canvas.crop((0, 0, column, canvas.height)), "back": canvas.crop((column, 0, canvas.width, canvas.height))}
        for side in ("left", "right"):
            parts[side] = Image.open(args.pose_dir / f"{side}.png").convert("RGB")
    for name, image in parts.items():
        figure = clean_matte(remove(image, session=session))
        figure.crop(figure.getchannel("A").getbbox()).save(args.views_dir / f"{name}.png")


if __name__ == "__main__":
    main()
