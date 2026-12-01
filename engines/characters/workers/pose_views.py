#!/usr/bin/env python
"""Redraw a character's views in a neutral A-pose with Qwen Image Edit, ready for review.

Run with the Wan2GP venv, from the Wan2GP folder. ORIGINALS holds the drawn views (front.png, back.png, and left.png
and/or right.png). OUT receives frontback.png (one canvas, so the two agree), left.png and right.png.

A side view is re-posed from its own drawing because a side generated from the front alone comes out too thin. A side
the sheet doesn't show is drawn as the opposite of the finished one.
"""
import argparse
import os
import sys
import time
from pathlib import Path

from PIL import Image

WAN_DIR = Path(os.environ.get("TURNAROUND_WAN_DIR", Path.home() / "Wan2GP"))
sys.path.insert(0, str(WAN_DIR))
HEIGHT = 1024
MARGIN = 40
SIDE_NAMES = {"left": "right", "right": "left"}
FOUR_SLOTS = {"front": 640, "right": 384, "back": 640, "left": 384}   # --layout four canvas, left to right
KEEP = ("Keep the character identical: same face, eyes, hair, facial hair, outfit, colors, proportions and art style. "
        "Do not add or remove anything. Plain white background, no shadows, full body. ")


def place(canvas, path, center_x):
    figure = Image.open(path).convert("RGBA")
    figure = figure.crop(figure.getchannel("A").getbbox())
    scale = (HEIGHT - 2 * MARGIN) / figure.height
    resized = figure.resize((round(figure.width * scale), HEIGHT - 2 * MARGIN), Image.LANCZOS)
    canvas.paste(resized, (center_x - resized.width // 2, MARGIN), resized)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("originals", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--targets", default="frontback,left,right", help="comma-separated: frontback, left, right")
    parser.add_argument("--keep", default="", help="details that must survive, such as which wrist has the band")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--layout", choices=("split", "four", "front", "view", "threequarter"), default="split",
                        help="split: front and back on one canvas, each side its own edit. four: all four views in one edit (four.png), so they "
                             "share one drawing. front: one front view (front.png), for the single-picture 3D model (Pixal3D). "
                             "view: like front, but drawn from the picture's own camera angle and perspective (front.png holds it). "
                             "threequarter: the drawn views in, ONE figure in A-pose turned --yaw degrees from the front (front.png), for the single-picture 3D model")
    parser.add_argument("--yaw", type=float, default=40.0,
                        help="threequarter: how far to turn the figure from the front, in degrees; the app asks for the same angle from solidify.py --yaw")
    parser.add_argument("--text", default="", help="no drawing: draw the character from this description instead")
    args = parser.parse_args()
    args.out = args.out.resolve()
    args.originals = args.originals.resolve()
    targets = args.targets.split(",")
    keep = KEEP + args.keep

    from shared.api import init
    session = init(root=WAN_DIR, cli_args=["--attention", "sdpa", "--profile", "4"], console_output=False)

    def edit(references, prompt, resolution, output, negative=" "):
        start = time.time()
        job = session.submit_task({
            "model_type": "qwen_image_21_7B", "image_mode": 1, "prompt": prompt, "negative_prompt": negative, "image_refs": [str(r) for r in references],
            "video_prompt_type": "KI" if references else "", "resolution": resolution, "video_length": 1, "num_inference_steps": 40, "guidance_scale": 4.0, "seed": args.seed,
            "batch_size": 1, "remove_background_images_ref": 0, "custom_settings": {"qwen21_kv_cache": "Disabled", "rgba": "Disabled"},
        })
        for event in job.events.iter(timeout=0.5):
            if event.kind == "error":
                print(output.name, event.data, flush=True)
        files = job.result().generated_files
        if not files:
            raise SystemExit(f"Error: the image edit for {output.stem} produced nothing.")
        Image.open(files[-1]).convert("RGB").save(output)
        os.remove(files[-1])
        print(output.name, round(time.time() - start), "s", flush=True)

    # Palms down, thumbs forward: the Mixamo rest pose every library clip is made for. "Hands open with fingers visible"
    # turned the palms to the camera (Goku, 2026-11-13), and a clip's wrist bend then tilted his hand sideways instead of
    # folding it flat (a handstand stood on its fingertips).
    pose = ("Standing straight, legs slightly apart, head upright and level, looking straight ahead, both arms straight and held out to the sides "
            "at 45 degrees down, away from the body, palms facing down toward the floor with the thumbs pointing forward, fingers together and relaxed. ")
    described = f"Full-body character design of {args.text.strip()}. " if args.text.strip() else ""
    if args.layout == "view":
        # A-pose, but the camera stays where the drawing had it: a three-quarter view stays three-quarter, a low angle stays low.
        # Pixal3D builds the shape in this picture's camera; solidify.py --face-front turns it to face the front afterwards.
        # Tested on a three-quarter Mewtwo (2026-11-11): "redraw ... in A-pose" alone turned it to face front and dropped the tail every time;
        # saying the camera doesn't move, "not a front view", plus the negative prompt keeps the angle (2 prompts x 2 seeds, all kept it).
        view_pose = ("Both arms straight and held out to the sides at 45 degrees down, away from the body, palms facing down toward the floor with the thumbs pointing forward, fingers together and relaxed, "
                     "legs straight and slightly apart. ")
        canvas = Image.new("RGB", (768, HEIGHT), "white")
        place(canvas, args.originals / "front.png", 384)
        source = args.out / "front_input.png"
        canvas.save(source)
        edit([source], "Change only the pose of the arms and legs to a neutral A-pose, one single full-body figure from head to feet. The camera "
             "does not move: keep the same viewing angle as this picture, the body stays turned exactly as much as it is now, the head and chest "
             "keep facing the same direction. This is not a front view. " + view_pose + keep + "Keep every part of the character, such as a tail. ",
             "768x1024", args.out / "front.png", negative="front view, facing the camera, symmetrical pose")
        return
    if args.layout == "threequarter":
        # Flow c: every view the sheet has (front first, at most three: front, one side, back) goes in as a
        # reference, and ONE figure in A-pose, turned a known angle from the front, comes out. One picture shows
        # the front and the side together, so Pixal3D builds the whole body in one pass and nothing is stitched
        # across views. The angle is asked for, not guessed: the app passes the same number to solidify.py --yaw.
        side = next((name for name in ("left", "right") if (args.originals / f"{name}.png").exists()), None)
        refs = [path for path in (args.originals / "front.png", args.originals / f"{side}.png" if side else None,
                                  args.originals / "back.png") if path is not None and path.exists()][:3]
        if not refs:
            raise SystemExit("Error: threequarter needs at least a front view to redraw.")
        turned = ("Standing straight, legs straight and slightly apart, head upright and level. Both arms straight and held out to the sides "
                  "at 45 degrees down, away from the body, palms facing down toward the floor with the thumbs pointing forward, fingers together and relaxed. ")
        edit(refs, f"Draw ONE single full-body figure of the exact same character as in these {len(refs)} views, in a neutral A-pose, turned "
             f"{args.yaw:g} degrees to the character's left, so the front of the body and one of its sides are seen at the same time. This is a "
             f"three-quarter view: it is not a front view and not a strict side profile. The camera is at the same height and distance as a front "
             "view. The whole figure is in the picture, from head to feet, with nothing cut off, standing on the ground. " + turned
             + "The images show this character from the front, from the side and from the back: build one figure that agrees with all of them. "
             + keep + "Keep every part of the character the views show: a tail, wings, a cape, a bag, bandages, armour — each one stays in the "
             "picture, attached where it is attached, as long as it is, and seen. A tail grows from the small of the back and curves out into the "
             "open space beside the legs: it is one of the most visible parts of this character. ",
             "768x1024", args.out / "front.png",
             negative="front view, facing the camera, strict profile, side view, back view, two figures, multiple characters, cropped figure, "
                      "missing tail, missing limb, text, shadow")
        return

    if args.layout == "front":
        original = args.originals / "front.png"
        if original.exists():
            canvas = Image.new("RGB", (768, HEIGHT), "white")
            place(canvas, original, 384)
            source = args.out / "front_input.png"
            canvas.save(source)
            edit([source], "Redraw this exact same character in a neutral A-pose, seen straight from the front, one single full-body figure from head to feet. "
                 + pose + keep, "768x1024", args.out / "front.png")
        else:
            edit([], described + "One single figure seen straight from the front, in a neutral A-pose, full body from head to feet with nothing cut off. "
                 + pose + "Clean, well-lit illustration with clear colours. Plain white background, no shadows, no text. " + args.keep, "768x1024", args.out / "front.png")
        return

    four_prompt = ("as a character turnaround: from the front, from the side in strict profile facing right, from the back, and from the side in strict "
                   "profile facing left. Standing straight, legs slightly apart, head upright and level, looking straight ahead. In the front and back views "
                   "both arms are straight and held out to the sides at 45 degrees down, away from the body, palms facing down toward the floor with the thumbs pointing forward, fingers together and relaxed; in the side "
                   "views the arm hangs straight down slightly away from the body. All four figures are exactly the same height and size, with the soles "
                   "of the feet on one line and the top of the head on one line. The figures must not touch. ")
    if args.layout == "four":
        # Slots, left to right: front, right side, back, left side. A missing side starts from the mirrored other side; a view
        # with nothing to start from is left empty for the model to draw.
        canvas = Image.new("RGB", (sum(FOUR_SLOTS.values()), HEIGHT), "white")
        x, placed = 0, 0
        for name, width in FOUR_SLOTS.items():
            path = args.originals / f"{name}.png"
            if not path.exists() and name in SIDE_NAMES and (args.originals / f"{SIDE_NAMES[name]}.png").exists():
                mirrored = args.out / f"{name}_mirrored_input.png"
                Image.open(args.originals / f"{SIDE_NAMES[name]}.png").transpose(Image.FLIP_LEFT_RIGHT).save(mirrored)
                path = mirrored
            if path.exists():
                place(canvas, path, x + width // 2)
                placed += 1
            x += width
        if placed:
            source = args.out / "four_input.png"
            canvas.save(source)
            missing = "" if placed == 4 else "Where a view is missing, draw it so it matches the others exactly. "
            edit([source], "Redraw this exact same character in a neutral A-pose, shown four times in a row, " + four_prompt + missing + keep,
                 f"{canvas.width}x{HEIGHT}", args.out / "four.png")
        else:
            edit([], described + "The same single character shown four times in a row on a plain white background, in a neutral A-pose, " + four_prompt
                 + "Clean, well-lit illustration with clear colours, no shadows, no text. " + args.keep, f"{canvas.width}x{HEIGHT}", args.out / "four.png")
        return

    frontback = args.out / "frontback.png"
    if "frontback" in targets:
        canvas = Image.new("RGB", (1536, HEIGHT), "white")
        place(canvas, args.originals / "front.png", 384)
        place(canvas, args.originals / "back.png", 1152)
        source = args.out / "frontback_input.png"
        canvas.save(source)
        edit([source], "Redraw this exact same character in a neutral A-pose, shown from the front on the left and from the back on the right. Standing straight, "
             "legs slightly apart, both arms straight and held out to the sides at 45 degrees down, away from the body, palms facing down toward the floor with the thumbs pointing forward, fingers together and relaxed. "
             "Same size in both views. The two figures must not touch. " + keep, "1536x1024", frontback)

    # Sides with a drawing come first, because a side without one is derived from a finished side.
    order = sorted(SIDE_NAMES, key=lambda side: not (args.originals / f"{side}.png").exists())
    for side in order:
        output = args.out / f"{side}.png"
        original = args.originals / f"{side}.png"
        if side not in targets:
            continue
        if original.exists():
            canvas = Image.new("RGB", (768, HEIGHT), "white")
            place(canvas, original, 384)
            source = args.out / f"{side}_input.png"
            canvas.save(source)
            edit([source, frontback], f"Redraw the character from the first image, still seen from the side in strict profile and facing to the {side} of the image, one single figure. "
                 "Fix only the pose: stand straight, head upright and level, looking straight ahead, chin up, arm hanging straight down slightly away from the body, hand open. "
                 "Keep the side-view body depth, face, hair and clothing of the first image. The second image shows the same character for reference. " + keep, "768x1024", output)
        else:
            opposite = args.out / f"{SIDE_NAMES[side]}.png"
            edit([opposite, frontback], f"Show this exact same character from the opposite side: one single full-body figure in strict profile facing to the {side} of the image, "
                 "the same pose, height, body depth and proportions as the first image. Head upright and level. The second image shows the front and back of the same character. "
                 "Clothing and accessories belong on the correct side of the body as shown there. " + keep, "768x1024", output)


if __name__ == "__main__":
    main()
