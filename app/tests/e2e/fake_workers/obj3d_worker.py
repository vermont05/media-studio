#!/usr/bin/python3 -I
"""The fake obj3d_worker (ltx-studio's 3D shape+texture step): the "[3d] STAGE ..." / "[3d] progress n/m"
marker lines studio/oneshot.py's MarkerStages reads, and a real .glb at --out made through the Hunyuan3D
venv's trimesh. Invoked exactly the way the objects module invokes the real worker. No GPU.
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"


def main():
    argv = sys.argv[1:]
    out = argv[argv.index("--out") + 1] if "--out" in argv else "model.glb"
    textured = "--no-texture" not in argv
    Path(out).parent.mkdir(parents=True, exist_ok=True)

    def stage(name, steps=3, seconds=0.35):
        print(f"[3d] STAGE {name}", flush=True)
        for step in range(steps):
            print(f"[3d] progress {step + 1}/{steps}", flush=True)
            time.sleep(seconds)

    stage("load", 2, 0.2)
    stage("shape", 4, 0.35)
    if textured:
        stage("texture", 4, 0.35)
    answer = subprocess.run([HY_PYTHON, str(HERE / "make_glb.py"), out], capture_output=True, text=True, timeout=120)
    if answer.returncode != 0:
        sys.stderr.write(f"fake obj3d_worker: glb failed: {answer.stderr[-200:]}\n")
        sys.exit(1)
    stage("export", 2, 0.15)
    print(f"[3d] done {out}", flush=True)


main()
