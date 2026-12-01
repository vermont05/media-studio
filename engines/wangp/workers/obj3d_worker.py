"""Image -> textured 3D model (GLB) worker. Runs inside the Wan2GP venv. Powered by WanGP.

usage: obj3d_worker.py --image photo.png --out model.glb [--engine hunyuan|trellis] [--name "red robot"]

hunyuan: Hunyuan3D 2.1 Shape (3B) + Hunyuan3D 2.1 Paint PBR textures
trellis: TRELLIS.2 Shape (4B) + TRELLIS.2 Texture PBR textures
Background removal (BiRefNet) is automatic inside WanGP.
"""

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

WANGP = Path(os.environ.get("MEDIA_WANGP_DIR") or Path(__file__).resolve().parents[1] / "upstream").resolve()
sys.path.insert(0, str(WANGP))

ENGINES = {
    "hunyuan": {
        "model_type": "hunyuan3d_21_shape",
        "temporal_upsampling": "hunyuan3d_paint",
        "temporal_postprocessing_parameters": {
            "texture_views": "8_768", "texture_size": 2048, "texture_max_faces": 40000, "texture_guidance": 3.0,
        },
    },
    "trellis": {
        "model_type": "trellis2_shape",
        "temporal_upsampling": "trellis2_texture",
        "temporal_postprocessing_parameters": {
            "texture_resolution": 1024, "texture_size": 2048, "texture_max_faces": 0, "texture_guidance": 1.0,
        },
    },
}

# Optional texturer override. SUPRA-Tex projects the photo itself onto the side it shows (faces, print and
# logos stay sharp) and completes the hidden side in 3D; Hunyuan Paint repaints everything from 8 views.
TEXTURERS = {
    "supratex": ("supratex", {"texture_size": 2048, "texture_max_faces": 0}),
}


def log(msg):
    print(f"[3d] {msg}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engine", choices=list(ENGINES), default="hunyuan")
    ap.add_argument("--name", default="object")
    ap.add_argument("--no-texture", action="store_true")
    ap.add_argument("--texturer", choices=["default", *TEXTURERS], default="default")
    ap.add_argument("--seed", type=int, default=-1)
    ap.add_argument("--profile", default="4")
    ap.add_argument("--mesh", help="texture this existing mesh with SUPRA-Tex instead of generating a shape (--image = front view)")
    ap.add_argument("--max-faces", type=int, default=200000, help="with --mesh: reduce the mesh to this many faces first")
    for side in ("left", "back", "right"):
        ap.add_argument(f"--{side}", help=f"with --mesh: {side} view, also projected onto the mesh")
    a = ap.parse_args()
    a.image, a.out = (str(Path(p).resolve()) for p in (a.image, a.out))
    extra = {side: str(Path(getattr(a, side)).resolve()) for side in ("left", "back", "right") if getattr(a, side)}
    if a.mesh:
        a.mesh = str(Path(a.mesh).resolve())

    os.chdir(WANGP)
    from shared.api import init

    t0 = time.time()
    # TRELLIS.2 crashes in the default "Comfy Kitchen" int8 kernels (fused residual path), so it
    # uses its own copy of the WanGP config with the Triton int8 backend.
    cfg = {}
    if a.engine == "trellis":
        cfg["config_path"] = Path(__file__).resolve().parent / "trellis_cfg" / "wgp_config.json"
    session = init(root=WANGP, cli_args=["--attention", "sdpa", "--profile", a.profile], console_output=True, **cfg)
    if a.mesh:
        from PIL import Image
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import supratex_mv
        supratex_mv.install()
        supratex_mv.set_views({k: Image.open(v) for k, v in extra.items()}, log=lambda m: print(m, flush=True))
        settings = session.get_default_settings("supratex_texture")
        settings.update({"model_type": "supratex_texture", "prompt": a.name, "image_refs": [a.image], "custom_guide": a.mesh,
                         "seed": a.seed, "custom_settings": {"max_faces": a.max_faces, "texture_size": 2048}})
        log(f"STAGE painting the mesh with SUPRA-Tex from {1 + len(extra)} view(s): front{''.join(', ' + k for k in extra)}…")
        return run(session, settings, a, t0)
    eng = ENGINES[a.engine]
    settings = session.get_default_settings(eng["model_type"])
    settings.update({
        "model_type": eng["model_type"],
        "prompt": a.name,
        "image_refs": [a.image],
        "seed": a.seed,
    })
    if not a.no_texture:
        settings["temporal_upsampling"] = eng["temporal_upsampling"]
        settings["temporal_postprocessing_parameters"] = eng["temporal_postprocessing_parameters"]
        if a.texturer != "default":
            settings["temporal_upsampling"], settings["temporal_postprocessing_parameters"] = TEXTURERS[a.texturer]

    log(f"STAGE building 3D model with {a.engine} ({'shape only' if a.no_texture else 'shape + ' + (a.texturer if a.texturer != 'default' else 'texture')})…")
    return run(session, settings, a, t0)


def run(session, settings, a, t0):
    job = session.submit_task(settings)
    # WanGP sends a stream of progress events. Many carry no step count (None/None), and they
    # interleave with the real step updates, so we only report a step-less event when it starts a
    # new stage, and we name stages from the pipeline's own title ("Denoising Shape", ...).
    from shared.api import extract_status_phase_label
    FRIENDLY = {"loading_model": "Loading models", "encoding_text": "Reading the photo",
                "decoding": "Building the mesh", "inference": "Working"}
    label, shown = None, None
    for ev in job.events.iter(timeout=0.5):
        if ev.kind != "progress":
            continue
        p = ev.data
        title = extract_status_phase_label(p.status) or p.raw_phase or FRIENDLY.get(p.phase, p.phase)
        if title.startswith("Loading") or p.phase == "loading_model":
            title = "Loading models"
        elif title.startswith("Upsampling - "):
            title = "Starting the texturer"
        elif title.startswith("Saving File"):
            title = "Saving the model"
        has_steps = p.current_step is not None and p.total_steps
        if not has_steps and title == label:
            continue  # step-less echo of the stage we're already showing
        label = title
        text = f"{title} {min(p.current_step, p.total_steps)}/{p.total_steps}" if has_steps else f"{title}…"
        if text != shown:
            shown = text
            log(f"progress {text}")
    res = job.result()
    if not res.success:
        for e in res.errors:
            log(f"ERROR {e.message}")
        sys.exit(2)
    files = [f for f in res.generated_files if str(f).lower().endswith((".glb", ".gltf", ".obj", ".ply"))]
    log(f"generated: {res.generated_files}")
    if not files:
        log("ERROR no 3D file produced")
        sys.exit(3)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(files[-1], a.out)
    log(f"DONE {a.out} total {int(time.time() - t0)}s")


if __name__ == "__main__":
    main()
