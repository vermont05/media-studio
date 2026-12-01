#!/usr/bin/env python
"""Score how well a run's views agree with each other (drift). Usage: view_drift.py VIEWS_DIR [--overlay OUT.png] [--json OUT.json]

The shape step reads every view on its own: it crops each to its bounding box, scales it to fill the same square and
centres it (hy3dgen's recenter). So if one view's hair reaches higher, or its feet lower, that whole figure comes out
smaller and shifted against the others, and the model gets four slightly different bodies. This measures the views in
that same frame:

  - height drift: each view is matched row by row against the front by its colours (hair, skin, top, belt, trousers,
    boots...), finding the vertical scale and shift that line it up best. 0 % scale and 0 % shift is a perfect match;
    a belt 3 % of the height lower in the side view than in the front shows up as shift or scale.
  - mismatch: how different the rows' colours stay after that best line-up (details that moved or changed).
  - silhouette: front against the mirrored back, and left against the mirrored right, as the shape model sees them
    (1.0 = identical outlines).

The overlay draws the four views as the shape model sees them, with lines at the front's main colour boundaries,
so drift is visible at a glance.
"""
import argparse, json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy.cluster.vq import kmeans2
from scipy.ndimage import uniform_filter1d

SIZE = 512
BORDER = 0.15          # hy3dgen's default border_ratio for the multi-view shape model
ORDER = ("front", "right", "back", "left")
CLUSTERS = 10
SCALES = np.linspace(0.88, 1.12, 49)
SHIFTS = np.arange(-40, 41)   # pixels in the 512 frame


def as_model_sees(path):
    """The view recentred and scaled the way the shape model reads it: (rgb float array, mask), SIZE x SIZE."""
    rgba = Image.open(path).convert("RGBA")
    alpha = np.array(rgba.getchannel("A")) > 128
    ys, xs = np.nonzero(alpha)
    figure = rgba.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
    scale = int(SIZE * (1 - BORDER)) / max(figure.size)
    w, h = max(1, int(figure.width * scale)), max(1, int(figure.height * scale))
    figure = figure.resize((w, h), Image.LANCZOS)
    canvas = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
    canvas.paste(figure, ((SIZE - w) // 2, (SIZE - h) // 2), figure)
    a = np.array(canvas)
    return a[..., :3].astype(np.float32), a[..., 3] > 128


def lab(rgb):
    c = rgb / 255.0
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    xyz = c @ np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]]).T
    xyz /= [0.9505, 1.0, 1.089]
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def row_profiles(views):
    """Per view, per row: the share of each colour cluster among the figure's pixels in that row (rows x CLUSTERS)."""
    pixels = np.concatenate([lab(rgb[mask]) for rgb, mask in views.values()])
    rng = np.random.default_rng(0)
    sample = pixels[rng.choice(len(pixels), min(len(pixels), 40000), replace=False)]
    centres, _ = kmeans2(sample, CLUSTERS, seed=0, minit="++")
    out = {}
    for name, (rgb, mask) in views.items():
        labels = np.full(mask.shape, -1)
        p = lab(rgb[mask])
        labels[mask] = np.argmin(((p[:, None] - centres[None]) ** 2).sum(-1), axis=1)
        hist = np.stack([(labels == k).sum(1) for k in range(CLUSTERS)], 1).astype(np.float32)
        hist = uniform_filter1d(hist, 5, axis=0)
        count = hist.sum(1, keepdims=True)
        out[name] = (hist / np.maximum(count, 1e-6), count[:, 0] > 2)
    return out, centres


def align(ref, other):
    """The vertical scale and shift (pixels) that best map ref rows onto other rows, and the mismatch then and unaligned."""
    rh, rv = ref
    oh, ov = other
    y = np.arange(SIZE)
    rows = np.nonzero(rv)[0]
    centre = SIZE / 2

    def cost(s, o):
        yy = np.round(centre + s * (rows - centre) + o).astype(int)
        inside = (yy >= 0) & (yy < SIZE)
        both = np.zeros(len(rows), bool); both[inside] = ov[yy[inside]]
        # rows the front has but the other view doesn't count as a full mismatch, so the ends line up too
        d = np.ones(len(rows))
        d[both] = 0.5 * np.abs(rh[rows[both]] - oh[yy[both]]).sum(1)
        return float(d.mean())

    best = min((cost(s, o), s, o) for s in SCALES for o in SHIFTS)
    return dict(scale=best[1], shift=best[2], mismatch=best[0], mismatch_unaligned=cost(1.0, 0))


def iou(a, b):
    return float((a & b).sum() / max((a | b).sum(), 1))


def measure(views_dir):
    """The drift report for a folder of views (see the module docstring), plus the views as the model sees them."""
    views = {name: as_model_sees(views_dir / f"{name}.png") for name in ORDER if (views_dir / f"{name}.png").exists()}
    profiles, _ = row_profiles(views)
    rows = np.nonzero(profiles["front"][1])[0]
    height = rows.max() - rows.min()
    report = {"views": {}}
    for name in views:
        if name != "front":
            a = align(profiles["front"], profiles[name])
            report["views"][name] = dict(scale_pct=round((a["scale"] - 1) * 100, 1), shift_pct=round(a["shift"] / height * 100, 1),
                                         scale=a["scale"], shift_px=int(a["shift"]),
                                         mismatch=round(a["mismatch"], 3), mismatch_unaligned=round(a["mismatch_unaligned"], 3))
    return report, views, profiles


def body_centre_x(alpha):
    """The figure's middle across, taken over its legs and lower body (45-95 % down), where hair, arms and hands don't reach."""
    ys, xs = np.nonzero(alpha)
    top, bottom = ys.min(), ys.max()
    band = (ys > top + 0.45 * (bottom - top)) & (ys < top + 0.95 * (bottom - top))
    return float((xs[band].min() + xs[band].max()) / 2)


def aligned_frames(views_dir, vertical=True, body_centre=False):
    """Each view framed the way the shape model frames it, then moved so its rows line up with the front's: the
    corrected SIZE x SIZE RGBA images, for shape_mv.py --align. Views not lined up (a big mismatch) are left as framed."""
    report, views, _ = measure(views_dir)
    frames = {}
    for name in views:
        rgba = Image.open(views_dir / f"{name}.png").convert("RGBA")
        alpha = np.array(rgba.getchannel("A")) > 128
        ys, xs = np.nonzero(alpha)
        figure = rgba.crop((xs.min(), ys.min(), xs.max() + 1, ys.max() + 1))
        scale = int(SIZE * (1 - BORDER)) / max(figure.size)
        v = report["views"].get(name)
        s, o = (v["scale"], v["shift_px"]) if v and vertical else (1.0, 0)
        crop_alpha = np.array(figure.getchannel("A")) > 128
        dx = (figure.width / 2 - body_centre_x(crop_alpha)) if body_centre else 0.0   # crop pixels
        # front row y sits at centre + s*(y - centre) + o in this view: undo that, about the frame's centre
        scale /= s
        w, h = max(1, round(figure.width * scale)), max(1, round(figure.height * scale))
        figure = figure.resize((w, h), Image.LANCZOS)
        y0 = round(SIZE / 2 + ((SIZE - h * s) / 2 - SIZE / 2 - o) / s)
        canvas = Image.new("RGBA", (SIZE, SIZE), (255, 255, 255, 0))
        canvas.paste(figure, ((SIZE - w) // 2 + round(dx * w / max(1, crop_alpha.shape[1])), y0), figure)
        frames[name] = canvas
    return frames, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("views", type=Path)
    parser.add_argument("--overlay", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    report, views, profiles = measure(args.views)
    sil = {}
    if "back" in views:
        sil["front_back"] = round(iou(views["front"][1], views["back"][1][:, ::-1]), 3)
    if "left" in views and "right" in views:
        sil["left_right"] = round(iou(views["left"][1], views["right"][1][:, ::-1]), 3)
    report["silhouette"] = sil
    # One number: the worst view's line-up error in % of height (a scale error counts at the head and feet, half the height out).
    worst = max([abs(v["scale_pct"]) / 2 + abs(v["shift_pct"]) for v in report["views"].values()] or [0])
    report["height_drift_pct"] = round(worst, 1)
    report["mismatch"] = round(max([v["mismatch"] for v in report["views"].values()] or [0]), 3)

    if args.overlay:
        # Lines at the rows where the front's colours change most (hair to face, top to belt, belt to trousers...).
        fh = profiles["front"][0]
        change = np.zeros(SIZE); change[1:] = 0.5 * np.abs(np.diff(fh, axis=0)).sum(1) * profiles["front"][1][1:]
        lines = []
        for y in np.argsort(-change):
            if change[y] < 0.06 or len(lines) == 10:
                break
            if all(abs(y - l) > 12 for l in lines):
                lines.append(int(y))
        sheet = Image.new("RGB", (SIZE * len(views), SIZE + 28), "white")
        draw = ImageDraw.Draw(sheet)
        for i, (name, (rgb, mask)) in enumerate(views.items()):
            tile = np.where(mask[..., None], rgb, 255).astype(np.uint8)
            sheet.paste(Image.fromarray(tile), (i * SIZE, 28))
            v = report["views"].get(name)
            label = name if v is None else f"{name}: scale {v['scale_pct']:+.1f}%  shift {v['shift_pct']:+.1f}%"
            draw.text((i * SIZE + 8, 8), label, fill=(0, 0, 0))
        for y in lines:
            for x in range(0, sheet.width, 8):
                draw.line([(x, y + 28), (x + 4, y + 28)], fill=(220, 0, 60))
        sheet.save(args.overlay)
    text = json.dumps(report)
    print(text)
    if args.json:
        args.json.write_text(text)


if __name__ == "__main__":
    main()
