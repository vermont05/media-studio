"""Character swap worker (runs inside the Wan2GP venv). Powered by WanGP.

usage: swap_worker.py --video in.mp4 --image character.png --out out.mp4 [--target person] [--prompt ...] [--seconds 4]

1. SAM3 "Magic Mask" finds the target (default: "person") in every frame -> mask video
2. Wan2.2 Animate 14B in Replace mode puts the reference character into the masked area,
   keeping the original motion, expressions and background (+ relighting LoRA).
"""

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# engines/wangp/upstream (the install's checkout); MEDIA_WANGP_DIR overrides it
WANGP = Path(os.environ.get("MEDIA_WANGP_DIR") or HERE.parent / "upstream").resolve()
sys.path.insert(0, str(WANGP))
LORAS = {  # step-distill LoRAs that work with Wan2.2 Animate (i2v 14B); a full URL or file name also works
    "lightx2v": "https://huggingface.co/DeepBeepMeep/Wan2.1/resolve/main/loras_accelerators/Wan21_I2V_14B_lightx2v_cfg_step_distill_lora_rank64.safetensors",
}



def log(msg):
    print(f"[swap] {msg}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", default="person")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--profile", default="4")
    ap.add_argument("--size", default="832x480", help="working size WxH for a landscape clip (portrait clips use HxW)")
    ap.add_argument("--lora", default="", help="step-distill LoRA: lightx2v, or a URL / file name in WanGP's loras/wan_i2v")
    ap.add_argument("--mask-only", action="store_true")
    a = ap.parse_args()
    a.video, a.image, a.out = (str(Path(p).resolve()) for p in (a.video, a.image, a.out))

    os.chdir(WANGP)
    # AMD boxes: onnxruntime has no GPU provider, so the Animate pose step (YOLOX + DWPose) would run on the
    # CPU; route those sessions through torch on the GPU instead (no-op where onnxruntime has CUDA).
    sys.path.insert(0, str(HERE))
    try:
        import ort_on_torch
        ort_on_torch.install()
    except ImportError as error:
        log(f"pose step stays on onnxruntime ({error})")
    from shared.api import init

    t0 = time.time()
    session = init(root=WANGP, cli_args=["--attention", "sdpa", "--profile", a.profile], console_output=True)

    # --- 1. automatic mask -------------------------------------------------
    from shared import magic_mask
    from shared.utils.download import process_files_def

    import subprocess

    import imageio.v2 as imageio
    import numpy as np

    log("STAGE 1/2: finding the '%s' in every frame (SAM3)…" % a.target)
    process_files_def(**magic_mask.query_download_def())
    work = Path(a.out).parent / "_work"
    work.mkdir(parents=True, exist_ok=True)

    # 1a. Normalize the source: trim to the requested length, shrink to Wan's working size
    #     (portrait or landscape box), even dimensions, constant frame rate, no audio.
    rd = imageio.get_reader(a.video)
    meta = rd.get_meta_data()
    w, h = meta.get("size", (832, 480))
    rd.close()
    landscape = w >= h
    size_w, size_h = (int(v) for v in a.size.lower().split("x"))
    box_w, box_h = (size_w, size_h) if landscape else (size_h, size_w)
    resolution = f"{box_w}x{box_h}"
    src = str(work / (Path(a.out).stem + "-src.mp4"))
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", a.video, "-t", str(a.seconds),
                        "-vf", f"scale={box_w}:{box_h}:force_original_aspect_ratio=decrease:force_divisible_by=16",
                        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", src],
                       capture_output=True, text=True)
    if r.returncode != 0:
        log("ERROR could not read your video: " + r.stderr[-300:])
        sys.exit(2)
    rd = imageio.get_reader(src)
    fps = rd.get_meta_data().get("fps", 30) or 30
    video = np.stack([f[..., :3] for f in rd])
    rd.close()
    n = len(video)
    log(f"source: {w}x{h} -> {video.shape[2]}x{video.shape[1]}, {n} frames @ {fps:g} fps")

    # 1b. SAM3's tracker crashes if the target isn't visible in the first frame, so find the
    #     first frame where it appears and track from there (earlier frames stay unmasked).
    start = None
    for i in range(0, n, 3):
        if magic_mask.generate_keyword_masks(video[i:i + 1], a.target, no_hole=True)[0].any():
            start = i
            break
    if start is None:
        log(f"ERROR no '{a.target}' found in the video. Try a different description in Options → Who to replace.")
        sys.exit(3)
    if start:
        log(f"'{a.target}' first appears at frame {start}; earlier frames stay unchanged")
    masks = np.zeros(video.shape[:3], dtype=bool)
    masks[start:] = magic_mask.generate_keyword_masks(video[start:], a.target, no_hole=True).astype(bool)
    mask_path = magic_mask.save_mask_video(src, masks, fps, [a.target], output_dir=str(work))
    log(f"mask ready: {mask_path} ({int(time.time() - t0)}s)")
    if a.mask_only:
        return

    # --- 2. Wan Animate replace -------------------------------------------
    frames = max(5, (n - 1) // 4 * 4 + 1)

    settings = {
        "model_type": "animate",
        "prompt": a.prompt or "The character from the reference image performs the same motion as the person in the video, natural lighting.",
        "video_prompt_type": "PVBAIH#1",  # Replace person in control video by person in ref image + relighting
        "video_guide": src,
        "video_mask": mask_path,
        "image_refs": [a.image],
        "resolution": resolution,
        "video_length": frames,
        "num_inference_steps": a.steps,
        "guidance_scale": 1.0,
        "seed": a.seed,
        "force_fps": "control",
    }
    if a.lora:
        settings["activated_loras"] = [LORAS.get(a.lora, a.lora)]
        settings["loras_multipliers"] = "1"
    log(f"STAGE 2/2: swapping character ({resolution}, {frames} frames, {a.steps} steps)…")
    job = session.submit_task(settings)
    last = -1
    for ev in job.events.iter(timeout=0.5):
        if ev.kind == "progress":
            p = ev.data
            if p.current_step != last:
                last = p.current_step
                log(f"progress {p.phase} step {p.current_step}/{p.total_steps}")
    res = job.result()
    if not res.success:
        for e in res.errors:
            log(f"ERROR {e.message}")
        sys.exit(2)
    src = res.generated_files[-1]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, a.out)
    log(f"DONE {a.out} total {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
