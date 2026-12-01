"""Multi-view image -> 3D shape (GLB, no texture) with Tencent Hunyuan3D-2mv. Runs in ~/Hunyuan3D-2/.venv.

usage: mv_shape_worker.py --front f.png [--left l.png] [--back b.png] [--right r.png] --out mesh.glb [--fast] [--seed N]

Views: "left" = the object's LEFT side (a character in it faces screen-left), "right" = its right side.
Pictures without transparency get their background removed (rembg). Progress lines are prefixed "[3d] "
in the same format as obj3d_worker.py so the page's pipeline strip can follow along.
"""

import argparse
import os
import sys
import time
from pathlib import Path

HY = Path(os.environ.get("MEDIA_HUNYUAN3D_DIR") or Path(__file__).resolve().parents[1] / "upstream").resolve()
sys.path.insert(0, str(HY))


def log(msg):
    print(f"[3d] {msg}", flush=True)


def has_alpha(im):
    if im.mode != "RGBA":
        return False
    a = im.getchannel("A")
    lo, hi = a.getextrema()
    return lo < 250 and hi > 5


def main():
    ap = argparse.ArgumentParser()
    for side in ("front", "left", "back", "right"):
        ap.add_argument(f"--{side}")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fast", action="store_true", help="turbo model, 5 steps")
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--octree", type=int, default=380)
    ap.add_argument("--save-cutouts", help="folder to save the background-removed views (for texturing)")
    a = ap.parse_args()
    if not a.front:
        sys.exit("a front view is required")

    import torch
    from PIL import Image

    t0 = time.time()
    log("progress Loading models…")
    images = {}
    remover = None
    for side in ("front", "left", "back", "right"):
        path = getattr(a, side)
        if not path:
            continue
        im = Image.open(path)
        im = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
        if not has_alpha(im):
            log(f"progress Removing Background ({side})…")
            if remover is None:
                from hy3dgen.rembg import BackgroundRemover
                remover = BackgroundRemover()
            im = remover(im.convert("RGB"))
        images[side] = im.convert("RGBA")
        if a.save_cutouts:
            Path(a.save_cutouts).mkdir(parents=True, exist_ok=True)
            images[side].save(Path(a.save_cutouts) / f"{side}.png")
    log(f"views: {', '.join(images)}")

    from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

    log("progress Loading models…")
    sub = "hunyuan3d-dit-v2-mv-turbo" if a.fast else "hunyuan3d-dit-v2-mv"
    pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained("tencent/Hunyuan3D-2mv", subfolder=sub, variant="fp16")
    if a.fast:
        pipe.enable_flashvdm()
    steps = 5 if a.fast else 50
    seed = a.seed if a.seed >= 0 else int(time.time()) % 100000

    def on_step(i, t, outputs):
        log(f"progress Denoising Shape {i + 1}/{steps}")

    log(f"progress Denoising Shape 0/{steps}")
    kwargs = dict(image=images, num_inference_steps=steps, octree_resolution=a.octree, num_chunks=20000,
                  generator=torch.manual_seed(seed), output_type="trimesh")
    mesh = pipe(callback=on_step, callback_steps=1, enable_pbar=False, **kwargs)[0]
    log("progress Exporting Mesh…")
    from hy3dgen.shapegen import FaceReducer, FloaterRemover, DegenerateFaceRemover
    mesh = FloaterRemover()(mesh)
    mesh = DegenerateFaceRemover()(mesh)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    mesh.export(a.out)
    log(f"DONE {a.out} faces {len(mesh.faces)} seed {seed} total {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
