#!/usr/bin/env python
"""Pixal3D and SUPRA-Tex through WanGP. Run with the Wan2GP venv, from the Wan2GP folder.

  pixal3d_run.py shape IMAGE.png OUT.glb [--seed N]          one picture -> a mesh in the picture's camera (geometry only)
  pixal3d_run.py texture MESH.glb IMAGE.png OUT.glb [--seed N]  PBR textures for a mesh from the picture; a mesh carrying
                                                              Pixal3D's camera (solidify.py out) is painted pixel-aligned

IMAGE is the figure cut out on a transparent background. WanGP's default INT8 kernels (Comfy Kitchen CUTLASS) fail on
Pixal3D's layers on this card, so this runs with a private copy of WanGP's settings that uses the Triton INT8 kernels;
WanGP's own settings are left alone.
"""
import argparse, json, os, shutil, sys, time
from pathlib import Path

WAN_DIR = Path(os.environ.get("TURNAROUND_WAN_DIR", Path.home() / "Wan2GP"))
sys.path.insert(0, str(WAN_DIR))


def private_config(folder):
    config = json.loads((WAN_DIR / "wgp_config.json").read_text()) if (WAN_DIR / "wgp_config.json").exists() else {}
    config["int8_kernels"] = "triton"
    path = Path(folder) / "wangp-settings" / "wgp_config.json"   # WanGP wants this exact file name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(config))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("shape"); a.add_argument("image"); a.add_argument("output")
    b = sub.add_parser("texture"); b.add_argument("mesh"); b.add_argument("image"); b.add_argument("output")
    for p in (a, b):
        p.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    output = Path(args.output).resolve()

    from shared.api import init
    session = init(root=WAN_DIR, config_path=private_config(output.parent), cli_args=["--attention", "sdpa", "--profile", "4"], console_output=False)
    common = {"image_mode": 1, "prompt": "character", "image_refs": [str(Path(args.image).resolve())], "video_prompt_type": "I", "seed": args.seed, "batch_size": 1}
    if args.cmd == "shape":
        task = {"model_type": "pixal3d", "num_inference_steps": 12, "guidance_scale": 7.5, "custom_settings": {"max_faces": 500000}, **common}
    else:
        task = {"model_type": "supratex_texture", "num_inference_steps": 25, "custom_settings": {"max_faces": 0, "texture_size": 2048},
                "custom_guide": str(Path(args.mesh).resolve()), **common}
    start = time.time()
    job = session.submit_task(task)
    errors = []
    for event in job.events.iter(timeout=0.5):
        if event.kind == "error":
            errors.append(str(event.data))
    files = [f for f in job.result().generated_files if str(f).lower().endswith(".glb")]
    if not files:
        raise SystemExit(f"Error: {args.cmd} produced no mesh. {' '.join(errors)[:300]}")
    shutil.move(files[-1], output)
    print(json.dumps({"step": args.cmd, "seconds": round(time.time() - start)}), flush=True)


if __name__ == "__main__":
    main()
