#!/usr/bin/python3 -I
"""The distilled LTX pipeline, faked: the stage lines and tqdm bars studio/oneshot.py's VideoStages reads,
then a real (tiny) mp4 at --output-path made with ffmpeg. box.toml's [runtimes.ltx].python points at this
file, so the video module's command runs it unchanged. No models, no GPU.
"""
import subprocess
import sys
import time


def main():
    argv = sys.argv[1:]
    out = argv[argv.index("--output-path") + 1] if "--output-path" in argv else "video.mp4"
    print("prompt_encoder: gemma4-12b-with-proj-ltx-2.5-bf16", flush=True)
    time.sleep(0.6)
    print("Running denoising loop", flush=True)
    for step in range(4):
        print(f" {step * 25}%|████{step}  | {step}/4 [00:0{step}<00:04, 1.02s/it]", flush=True)
        time.sleep(0.5)
    print("video_upsampler: x2 spatial", flush=True)
    time.sleep(0.6)
    print("Running denoising loop", flush=True)
    for step in range(4):
        print(f" {step * 25}%|████{step}  | {step}/4 [00:0{step}<00:04, 1.01s/it]", flush=True)
        time.sleep(0.4)
    print("video_decoder + audio_decoder", flush=True)
    time.sleep(0.6)
    answer = subprocess.run(["ffmpeg", "-v", "error", "-y",
                             "-f", "lavfi", "-i", "testsrc=size=320x240:rate=12:duration=1",
                             "-f", "lavfi", "-i", "sine=frequency=220:duration=1",
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                             "-movflags", "+faststart", out], capture_output=True, text=True, timeout=120)
    if answer.returncode != 0:
        sys.stderr.write(f"fake ltx: ffmpeg failed: {answer.stderr[-200:]}\n")
        sys.exit(1)
    print(f"Video saved to {out}", flush=True)


main()
