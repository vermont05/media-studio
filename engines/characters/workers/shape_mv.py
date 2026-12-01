#!/usr/bin/env python
"""Hunyuan3D-2mv: RGBA views from slice_sheet.py to an untextured mesh."""
import argparse
import time
from pathlib import Path

import torch
from PIL import Image

from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline
from hy3dgen.shapegen.postprocessors import DegenerateFaceRemover, FaceReducer, FloaterRemover

VIEWS = ("front", "left", "back", "right")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("views_dir")
    parser.add_argument("output", help="output .glb path")
    parser.add_argument("--views", default=None, help="comma-separated subset to use, e.g. front,back,right")
    parser.add_argument("--steps", type=int, default=50)
    parser.add_argument("--guidance", type=float, default=7.5)
    parser.add_argument("--octree", type=int, default=380)
    parser.add_argument("--chunks", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=12345)
    parser.add_argument("--max-faces", type=int, default=0, help="decimate to this many faces (0 keeps all)")
    parser.add_argument("--frame", choices=("default", "align", "align-body", "body"), default="default",
                        help="how each view is framed: default = the model's own (each cropped to its bounds and centred); "
                             "align = heights lined up with the front (view_drift.py); body = centred on the legs, not the bounds")
    args = parser.parse_args()

    names = args.views.split(",") if args.views else VIEWS
    paths = {name: Path(args.views_dir) / f"{name}.png" for name in names}
    images = {name: Image.open(path).convert("RGBA") for name, path in paths.items() if path.exists()}
    if not images:
        raise SystemExit(f"no view images found in {args.views_dir}")
    print("views:", ", ".join(images))

    pipeline = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
        "tencent/Hunyuan3D-2mv", subfolder="hunyuan3d-dit-v2-mv", variant="fp16"
    )
    if args.frame != "default":
        import numpy as np
        from view_drift import aligned_frames
        frames, drift = aligned_frames(Path(args.views_dir), vertical="align" in args.frame, body_centre="body" in args.frame)
        images = {name: frames[name] for name in images}
        print("framing", args.frame, {k: (v["scale_pct"], v["shift_pct"]) for k, v in drift["views"].items()})

        def framed(image, border_ratio=0.15):   # the views arrive framed already: only put them on white
            a = image.astype(np.float32)
            mask = a[..., 3:] / 255
            rgb = (a[..., :3] * mask + 255 * (1 - mask)).clip(0, 255).astype(np.uint8)
            return rgb, (mask[..., 0] * 255).astype(np.uint8)
        pipeline.image_processor.recenter = framed
    start = time.time()
    mesh = pipeline(
        image=images,
        num_inference_steps=args.steps,
        guidance_scale=args.guidance,
        octree_resolution=args.octree,
        num_chunks=args.chunks,
        generator=torch.manual_seed(args.seed),
        output_type="trimesh",
    )[0]
    mesh = DegenerateFaceRemover()(FloaterRemover()(mesh))
    if args.max_faces:
        mesh = FaceReducer()(mesh, max_facenum=args.max_faces)
    print(f"{time.time() - start:.1f}s, {len(mesh.vertices)} vertices, {len(mesh.faces)} faces, peak VRAM {torch.cuda.max_memory_allocated() / 2**30:.1f} GiB")
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    mesh.export(args.output)


if __name__ == "__main__":
    main()
