"""Video through WanGP (runs inside the WanGP venv): the 8 GB path for text/image-to-video.

usage: video_worker.py --prompt "..." --out out.mp4 [--image first.png] [--model ltx2_22B_distilled_gguf_q4_k_m]
                       [--size 832x480] [--seconds 5] [--steps 8] [--seed -1] [--profile 4]

The 16 GB card runs LTX-2's official pipeline instead (engines/ltx). On 8 GB the same LTX 22B distilled model runs
as a Q4_K_M GGUF that MMGP streams from RAM; AMD adds em680's GGUF HIP kernels and the Gemma text encoder on the
iGPU through the environment (env/7600m.toml [process_env]). Measured on em680 (RX 7600M XT): 832x480, 7 s, 8 steps,
226-479 s per clip. Prints [video] STAGE / progress / DONE lines for the studio's stage reader.
"""
import argparse
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WANGP = Path(os.environ.get("MEDIA_WANGP_DIR") or HERE.parent / "upstream").resolve()
sys.path.insert(0, str(WANGP))
FPS = 24


def log(msg):
    print(f"[video] {msg}", flush=True)


def frames_for(model, seconds):
    """LTX wants 8k+1 frames (at least 17), Wan 4k+1 (at least 5)."""
    step, low = (8, 17) if model.startswith("ltx") else (4, 5)
    return max(low, int(round(seconds * FPS / step)) * step + 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prompt", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--image", default="")
    ap.add_argument("--model", default="ltx2_22B_distilled_gguf_q4_k_m")
    ap.add_argument("--size", default="832x480", help="WxH; for an image start WanGP follows the picture's aspect")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--profile", default="4")
    a = ap.parse_args()
    out = Path(a.out).resolve()
    image = str(Path(a.image).resolve()) if a.image else ""
    os.chdir(WANGP)
    from shared.api import init

    t0 = time.time()
    log("STAGE 1/2: loading the video model…")
    session = init(root=WANGP, cli_args=["--attention", "sdpa", "--profile", a.profile], console_output=True)
    settings = session.get_default_settings(a.model)
    settings.update({"model_type": a.model, "prompt": a.prompt, "resolution": a.size,
                     "video_length": frames_for(a.model, a.seconds), "num_inference_steps": a.steps, "seed": a.seed})
    if image:
        from PIL import Image
        settings["image_start"] = [Image.open(image).convert("RGB")]
        settings["image_prompt_type"] = "S"
    log(f"STAGE 2/2: making the clip ({a.size}, {settings['video_length']} frames, {a.steps} steps)…")
    job = session.submit_task(settings)
    last = None
    for ev in job.events.iter(timeout=0.5):
        if ev.kind == "progress":
            p = ev.data
            key = (p.phase, p.current_step)
            if key != last:
                last = key
                log(f"progress {p.phase} step {p.current_step}/{p.total_steps}")
    res = job.result()
    files = [f for f in (res.generated_files or []) if str(f).endswith(".mp4")]
    if not res.success or not files:
        for e in res.errors or []:
            log(f"ERROR {e.message}")
        if not res.errors:
            log("ERROR the video model produced no clip")
        sys.exit(2)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(files[-1], out)
    log(f"DONE {out} total {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
