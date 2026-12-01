#!/usr/bin/env python
"""Find the figures on a turnaround sheet and work out which view each one is.

Writes figure_N.png (RGBA) and analysis.json to OUT_DIR. Figures may sit in a row or a grid. CLIP finds the back view,
silhouette symmetry finds the front and rejects turned poses, and the direction a profile faces comes from where its
feet point. A sheet can show more poses than 2mv accepts, so 3/4 poses and views beyond two sides are marked `skip`.
"""
import argparse
import os
import subprocess
import json
from pathlib import Path

import numpy as np
import torch
from PIL import Image, UnidentifiedImageError
from rembg import new_session, remove
from scipy import ndimage
from transformers import CLIPModel, CLIPProcessor

from slice_sheet import clean_matte

CLIP_MODEL = "openai/clip-vit-large-patch14"
PROMPTS = {
    "front": "a full body character seen from the front, facing the camera, with the face visible",
    "side": "a full body character seen from the side in profile",
    "back": "a full body character seen from behind, showing the back of the head with no face visible",
    "other": "a full body character at a three-quarter angle",
}
MIN_FIGURE_AREA = 0.2  # of the largest figure; drops labels, props and stray matte
PAD = 30
TIGHT_GAP = 2  # pixels; pieces closer than this really are joined
MIN_FIGURE_HEIGHT = 0.6  # of the tallest piece in a merged group; shorter pieces are parts of a figure, not figures
MIN_BACK_SYMMETRY = 0.78  # a profile with a hidden face can score as a back; measured profiles reach 0.74, backs start at 0.82
MIN_WEAK_BACK_SCORE = 0.05  # measured: a back in A-pose 0.073, a 3/4 pose 0.007
MAX_SIDE_SYMMETRY = 0.85  # of the front's symmetry; measured profiles reach 0.75, a 3/4 pose 0.96


def separate_close_figures(solid, labels, count):
    """Split a merged group that holds several full-height pieces, such as two A-poses whose hands nearly touch. A short piece, such as a detached hat, stays with its nearest figure."""
    pieces, _ = ndimage.label(ndimage.binary_dilation(solid, iterations=TIGHT_GAP))
    result = labels.copy()
    next_label = count + 1
    for group in range(1, count + 1):
        inside = labels == group
        ids = [i for i in np.unique(pieces[inside]) if i != 0]
        if len(ids) < 2:
            continue
        spans = {i: np.flatnonzero((pieces == i).any(axis=0)) for i in ids}
        heights = {i: np.ptp(np.flatnonzero((pieces == i).any(axis=1))) + 1 for i in ids}
        areas = {i: (solid & (pieces == i)).sum() for i in ids}
        figures = [i for i in ids if heights[i] >= MIN_FIGURE_HEIGHT * max(heights.values()) and areas[i] >= MIN_FIGURE_AREA * max(areas.values())]
        if len(figures) < 2:
            continue
        centers = {i: spans[i].mean() for i in figures}
        for i in ids:
            owner = min(figures, key=lambda f: abs(centers[f] - spans[i].mean()))
            if owner != figures[0]:
                result[inside & (pieces == i)] = next_label + figures.index(owner) - 1
        next_label += len(figures) - 1
    return result, next_label - 1


def find_figures(alpha):
    """Bounding boxes (x0, y0, x1, y1) of the figures, in reading order. Nearby pieces of one figure are merged first."""
    solid = alpha > 128
    gap = max(3, round(min(alpha.shape) * 0.012))
    labels, count = ndimage.label(ndimage.binary_dilation(solid, iterations=gap))
    if count == 0:
        raise SystemExit("No character found in this image.")
    labels, count = separate_close_figures(solid, labels, count)
    areas = ndimage.sum(solid, labels, range(1, count + 1))
    boxes = []
    for index, slices in enumerate(ndimage.find_objects(labels)):
        if areas[index] >= MIN_FIGURE_AREA * areas.max():
            part = np.argwhere(solid[slices] & (labels[slices] == index + 1))
            y0, x0 = part.min(axis=0) + (slices[0].start, slices[1].start)
            y1, x1 = part.max(axis=0) + (slices[0].start, slices[1].start)
            boxes.append((int(x0), int(y0), int(x1) + 1, int(y1) + 1))
    # Boxes whose vertical spans overlap share a row; rows read top to bottom, each left to right.
    boxes.sort(key=lambda b: b[1])
    rows = []
    for box in boxes:
        row = next((r for r in rows if box[1] < (r[0][1] + r[0][3]) / 2), None)
        if row is None:
            rows.append([box])
        else:
            row.append(box)
    return [box for row in rows for box in sorted(row)]


def on_white_square(rgba):
    figure = rgba.crop(rgba.getchannel("A").getbbox())
    side = max(figure.size)
    square = Image.new("RGB", (side, side), (255, 255, 255))
    square.paste(figure, ((side - figure.width) // 2, (side - figure.height) // 2), figure.getchannel("A"))
    return square


def classify(figures):
    """Probabilities [figure, class] over PROMPTS."""
    device = "cpu"  # a generation may be using the GPU, and this takes only seconds on the CPU
    processor = CLIPProcessor.from_pretrained(CLIP_MODEL)
    model = CLIPModel.from_pretrained(CLIP_MODEL, use_safetensors=True).to(device).eval()
    inputs = processor(text=list(PROMPTS.values()), images=[on_white_square(f) for f in figures], return_tensors="pt", padding=True).to(device)
    with torch.inference_mode():
        scores = model(**inputs).logits_per_image.softmax(dim=-1).cpu().numpy()
    return scores


def facing(rgba):
    """Positive when the feet point image-right, negative when image-left, as a fraction of figure height."""
    alpha = np.array(rgba.getchannel("A")) > 128
    rows = np.flatnonzero(alpha.any(axis=1))
    top, bottom = rows[0], rows[-1]
    height = bottom - top + 1

    def center(start, end):
        return np.flatnonzero(alpha[top + int(start * height):top + int(end * height)].any(axis=0))

    feet, legs = center(0.94, 1.0), center(0.72, 0.88)
    if feet.size == 0 or legs.size == 0:
        return 0.0
    return float(((feet[0] + feet[-1]) - (legs[0] + legs[-1])) / 2 / height)


def symmetry(rgba):
    """Overlap of a figure's silhouette with its mirror image about its centre of mass, from 0 to 1."""
    alpha = np.array(rgba.getchannel("A")) > 128
    center = np.nonzero(alpha)[1].mean()
    margin = int(abs(alpha.shape[1] - 1 - 2 * center)) + 1
    padded = np.pad(alpha, ((0, 0), (margin, margin)))
    mirrored = np.roll(padded[:, ::-1], int(round(2 * (center + margin) - (padded.shape[1] - 1))), axis=1)
    return float((padded & mirrored).sum() / (padded | mirrored).sum())


def assign(scores, directions, symmetries):
    """One label per figure. CLIP finds the back but ranks a 3/4 pose above a true front, so the front is the most symmetric figure left."""
    names = list(PROMPTS)
    front, side, back = (scores[:, names.index(n)] for n in ("front", "side", "back"))
    labels = ["skip"] * len(scores)
    remaining = list(range(len(scores)))
    back_index = max(remaining, key=lambda i: back[i] - side[i])
    if back[back_index] > max(front[back_index], side[back_index]) and symmetries[back_index] >= MIN_BACK_SYMMETRY:
        labels[back_index] = "back"
        remaining.remove(back_index)
    front_index = max(remaining, key=lambda i: symmetries[i])
    labels[front_index] = "front"
    remaining.remove(front_index)
    if "back" not in labels:  # CLIP reads a back in an A-pose as a 3/4 view, though still far more back-like than a real 3/4 pose
        possible = [i for i in remaining if symmetries[i] >= MIN_BACK_SYMMETRY and back[i] >= MIN_WEAK_BACK_SCORE]
        if possible:
            weak_back = max(possible, key=lambda i: back[i])
            labels[weak_back] = "back"
            remaining.remove(weak_back)
    # A leftover nearly as symmetric as the front is a turned pose, which would mislead the shape step if it were called a profile.
    remaining = [i for i in remaining if symmetries[i] < MAX_SIDE_SYMMETRY * symmetries[front_index]]
    remaining.sort(key=lambda i: side[i] - scores[i, names.index("other")], reverse=True)
    sides = remaining[:2]
    if len(sides) == 2 and (directions[sides[0]] > 0) == (directions[sides[1]] > 0):
        # They appear to face the same way, so the clearer reading decides and the other takes the opposite side.
        clear, other = sorted(sides, key=lambda i: abs(directions[i]), reverse=True)
        labels[clear] = "right" if directions[clear] > 0 else "left"
        labels[other] = "left" if directions[clear] > 0 else "right"
    else:
        for i in sides:
            labels[i] = "right" if directions[i] > 0 else "left"
    return labels


BIREFNET_NEEDS_GB = 14   # measured: birefnet-general on the CPU peaks above 11 GB on a 768x1344 picture
LIGHT_MATTE = "isnet-general-use"   # measured: 1.2 GB, about 3 s on the same picture


def available_gb():
    """MemAvailable from /proc/meminfo, in GB (None where there is no /proc)."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1e6
    except OSError:
        pass
    return None


def matte_model(name):
    """The background remover to use. BiRefNet gives the cleanest edges but needs over 11 GB on the CPU; right after
    an image generation the image model still holds about 12 GB, and BiRefNet then gets the analysis killed for
    memory. So "auto" takes BiRefNet only when there is room, and the light ISNet otherwise."""
    if name != "auto":
        return name
    free = available_gb()
    if free is None or free >= BIREFNET_NEEDS_GB:
        return "birefnet-general"
    print(f"analyze_sheet: {free:.1f} GB free, using {LIGHT_MATTE} instead of birefnet-general", flush=True)
    return LIGHT_MATTE


NATIVE_PYTHON = Path(os.environ.get("TURNAROUND_NATIVE_PYTHON", Path.home() / "pixal3d-native/.venv/bin/python"))


def gpu_matte(picture, temp):
    """BiRefNet on the GPU over the whole picture (gpu_matte.py, in Pixal3D's environment), or None when there is no
    room on the GPU or it fails: the CPU matte then takes over. On the GPU it takes about 2 s and no RAM to speak of,
    and on the whole picture it drops a glowing aura that a crop would keep."""
    if not NATIVE_PYTHON.exists():
        return None
    try:
        done = subprocess.run([str(NATIVE_PYTHON), str(Path(__file__).with_name("gpu_matte.py")), str(picture), str(temp)],
                              capture_output=True, text=True, timeout=180)
        if done.returncode != 0 or not temp.exists():
            return None
        image = Image.open(temp).convert("RGBA")
        image.load()
        print("analyze_sheet: matte by BiRefNet on the GPU", flush=True)
        return image
    except (subprocess.TimeoutExpired, OSError):
        return None
    finally:
        temp.unlink(missing_ok=True)


def solid_alpha(image):
    """Every pixel fully in or fully out (EM680's cut-outs have no half-transparent pixels). Pixal3D reads a half-
    transparent pixel as partly empty, so a soft matte over an arm or the hair comes back as holes in the model."""
    alpha = np.array(image.getchannel("A"))
    solid = image.copy()
    solid.putalpha(Image.fromarray(np.where(alpha >= 128, 255, 0).astype(np.uint8)))
    return solid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sheet")
    parser.add_argument("out_dir")
    parser.add_argument("--rembg-model", default="auto",
                        help="auto: birefnet-general when there is room for it, else isnet-general-use")
    args = parser.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    try:
        sheet = Image.open(args.sheet).convert("RGB")
    except (UnidentifiedImageError, OSError):
        raise SystemExit("That file could not be read as an image.")
    sheet.save(out / "sheet.png")
    whole = gpu_matte(out / "sheet.png", out / "matte.tmp.png") if args.rembg_model == "auto" else None
    session = None if whole is not None else new_session(matte_model(args.rembg_model))
    boxes = find_figures(np.array((whole if whole is not None else remove(sheet, session=session)).getchannel("A")))
    if not boxes:
        raise SystemExit("Found no character in that image. Use a picture of a character on a plain background.")

    figures = []
    for x0, y0, x1, y1 in boxes:
        box = (max(0, x0 - PAD), max(0, y0 - PAD), min(sheet.width, x1 + PAD), min(sheet.height, y1 + PAD))
        # the GPU matte is cut once from the whole picture and cropped; the CPU one re-mattes each crop as before
        cut = whole.crop(box) if whole is not None else remove(sheet.crop(box), session=session)
        figures.append(clean_matte(solid_alpha(cut)))

    scores = classify(figures)
    directions = [facing(f) for f in figures]
    symmetries = [symmetry(f) for f in figures]
    labels = ["front"] if len(figures) == 1 else assign(scores, directions, symmetries)   # one picture: it is the front the model starts from

    result = []
    for index, (figure, label) in enumerate(zip(figures, labels)):
        figure.save(out / f"figure_{index}.png")
        result.append({"file": f"figure_{index}.png", "label": label, "box": boxes[index], "facing": round(directions[index], 3), "symmetry": round(symmetries[index], 3),
                       "scores": {name: round(float(s), 3) for name, s in zip(PROMPTS, scores[index])}})
    (out / "analysis.json").write_text(json.dumps({"figures": result}, indent=2))
    print(json.dumps([(r["label"], r["facing"], r["scores"]) for r in result]))


if __name__ == "__main__":
    main()
