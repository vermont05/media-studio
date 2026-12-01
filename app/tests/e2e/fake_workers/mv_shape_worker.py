#!/usr/bin/python3 -I
"""The fake mv_shape_worker (multi-view shape from the Hunyuan3D venv): the "[3d] ..." marker lines and a
real shape .glb at --out, plus the cutout pngs at --save-cutouts the objects module's texture step reads.
No GPU.
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"
SIDES = ("front", "left", "back", "right")


def png(path, tone):
    from PIL import Image
    Image.new("RGB", (128, 128), (tone, 200 - tone % 200, 120)).save(path)


def main():
    argv = sys.argv[1:]
    out = argv[argv.index("--out") + 1] if "--out" in argv else "shape.glb"
    cut_dir = Path(argv[argv.index("--save-cutouts") + 1] if "--save-cutouts" in argv else "cutouts")
    cut_dir.mkdir(parents=True, exist_ok=True)
    Path(out).parent.mkdir(parents=True, exist_ok=True)

    print("[3d] STAGE shape", flush=True)
    for step in range(5):
        print(f"[3d] progress {step + 1}/5", flush=True)
        time.sleep(0.35)
    answer = subprocess.run([HY_PYTHON, str(HERE / "make_glb.py"), out], capture_output=True, text=True, timeout=120)
    if answer.returncode != 0:
        sys.stderr.write(f"fake mv_shape_worker: glb failed: {answer.stderr[-200:]}\n")
        sys.exit(1)
    for index, side in enumerate(SIDES):
        if f"--{side}" in argv:
            png(cut_dir / f"{side}.png", 40 + index * 50)
    print("[3d] STAGE export", flush=True)
    print(f"[3d] done {out}", flush=True)


main()
