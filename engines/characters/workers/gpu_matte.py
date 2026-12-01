#!/usr/bin/env python
"""Cut a picture out with BiRefNet on the GPU (the same weights Pixal3D uses), as EM680's background remover does.

    <pixal3d-native python> gpu_matte.py IN.png OUT.png

Writes OUT.png (RGBA). Exits 3 without writing when there is no CUDA device or less than MIN_FREE_GB of free VRAM, so
the caller can fall back to a CPU matte. Run it on the WHOLE picture: on a crop padded with white, a glowing aura reads as
part of the figure and is kept.
"""
import os
import sys

MIN_FREE_GB = 4.5   # measured: 3.4 GB peak on a 768x1344 picture

sys.path.insert(0, os.path.join(os.environ.get("TURNAROUND_PIXAL3D_DIR", os.path.expanduser("~/pixal3d-native")), "Pixal3D"))


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    import torch
    if not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] / 1e9 < MIN_FREE_GB:
        sys.exit(3)
    from PIL import Image
    from pixal3d.pipelines.rembg.BiRefNet import BiRefNet
    model = BiRefNet()
    model.cuda()
    with torch.no_grad():
        cut = model(Image.open(sys.argv[1]).convert("RGB"))
    cut.save(sys.argv[2])


if __name__ == "__main__":
    main()
