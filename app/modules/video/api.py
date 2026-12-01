"""The video module: a prompt (optionally with a starting picture) becomes a clip from LTX's distilled model.

Two engines, picked by the env file's [video] engine (env/<gpu>.toml):
  "ltx"   (16 GB): LTX-2.5's official pipeline as a one-shot process in the engines/ltx venv, described below.
  "wangp" (8 GB):  engines/wangp/workers/video_worker.py runs LTX 22B distilled as a Q4 GGUF inside WanGP at the
                   env's size (832x480 on 8 GB), with em680's AMD speedups coming from [process_env].
The LTX pipeline is run exactly the way LTX Studio runs it — as a one-shot process in the LTX venv, not on a runner.

Same flags, model files, environment and stage reading as the turnaround app's media.py. The pipeline loads
its own models, so the residency manager only frees the GPU for it (studio/oneshot.py).
"""
import random
from pathlib import Path

from studio import llm, oneshot
from studio.errors import UserError

MODEL = "ltx-2.5-distilled"
SHAPES = {"Landscape 16:9": (704, 1280), "Portrait 9:16": (1280, 704), "Square 1:1": (960, 960)}
LENGTHS = {"Auto": None, "3 s": 73, "5 s": 121, "8 s": 193}  # frame counts the distilled pipeline is happy with
QUALITY = {"Fast (half res)": 0.5, "Standard": 1.0}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")  # what a video job can start from
MAX_PROMPT = 2000
SECONDS = {"Auto": 5.0, "3 s": 3.0, "5 s": 5.0, "8 s": 8.0}   # the wangp engine's clip lengths
TUNING = {"engine": "ltx", "size": "1280x704", "model": "ltx2_22B_distilled_gguf_q4_k_m", "steps": 8,
          "max_seconds": 8, "profile": 4}   # 16 GB defaults; env/<gpu>.toml [video] overrides


def tuning(config):
    """The env file's [video] table over the 16 GB defaults."""
    return {**TUNING, **(config.get("video") if isinstance(config.get("video"), dict) else {})}
TIMEOUT = 3600
ENHANCE_SYS = (
    "You write prompts for the LTX-2.5 text/image-to-video model, which generates video WITH audio. "
    "Rewrite the user's idea as ONE flowing paragraph (80-180 words), present tense, chronological. "
    "Describe: the subject and their appearance, the action as it unfolds, the setting, lighting and mood, "
    "camera framing and movement, and the sounds (ambience, effects; any spoken dialogue in quotes with the "
    "speaker's voice/tone). Be concrete and visual; no lists, no headings, no camera jargon overload, "
    "no text overlays. If an image is provided it is the FIRST FRAME: describe it faithfully and then what "
    "happens next. Keep everything the user asked for. Output only the prompt."
)


def _form(body):
    """The form as the module wants it: validated, defaults filled in (this is what Reuse refills)."""
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise UserError("Type a prompt first.")
    if len(prompt) > MAX_PROMPT:
        raise UserError(f"Keep the prompt under {MAX_PROMPT} characters.")
    shape = str(body.get("shape") or "Landscape 16:9")
    if shape not in SHAPES:
        raise UserError("That video shape isn't known.")
    length = str(body.get("length") or "Auto")
    if length not in LENGTHS:
        raise UserError("That video length isn't known.")
    quality = str(body.get("quality") or "Standard")
    if quality not in QUALITY:
        raise UserError("That video quality isn't known.")
    try:  # -1, null and an empty field all mean "pick one for me"
        seed = int(body.get("seed") if body.get("seed") not in (None, "") else -1)
    except (TypeError, ValueError):
        raise UserError("The seed must be a whole number (-1 picks a random one).")
    return {"prompt": prompt, "shape": shape, "length": length, "quality": quality,
            "seed": seed, "enhance": bool(body.get("enhance", True))}


def create(action, body, ctx):
    """generate needs a prompt; animate needs a prompt plus exactly one picture to start from."""
    if action not in ("generate", "animate"):
        raise UserError(f"video has no action {action}.")
    form = _form(body)
    form["action"] = action
    inputs = list(body.get("inputs") or [])
    if action == "animate" and not inputs:
        mentioned = [str(item) for item in (body.get("ingredients") or [])
                     if (ctx.db.get_asset(str(item)) or {}).get("kind") == "image"]
        if mentioned:
            inputs = [mentioned[0]]  # an @mentioned picture is the first frame, when none was picked
    if action == "animate":
        if len(inputs) != 1:
            raise UserError("Animate takes exactly one picture from the library.")
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or asset["kind"] != "image":
            raise UserError("Animate needs an image asset.")
        if Path(str(asset["path"])).suffix.lower() not in IMAGE_SUFFIXES:
            raise UserError("A video starts from a .png, .jpg, .jpeg or .webp picture.")
    form["inputs"] = inputs
    return form


def ltx_runtime(ctx):
    """The ltx engine (engines/ltx): the venv python, the upstream checkout (models live under it), and the
    memory modes from the env file's [runtimes.ltx] (offload, quant, transformer)."""
    spec = (ctx.config.get("runtimes") or {}).get("ltx")
    if not spec or not spec.get("python") or not spec.get("repo"):
        raise UserError("The ltx engine isn't installed on this box (./install.sh), and env [video] engine is \"ltx\".")
    return spec


def model_args(models, transformer, quant):
    """The model files the distilled pipeline needs, as CLI arguments (media.py's model_args)."""
    args = ["--transformer-path", models / "diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors",
            "--text-encoder-path", models / "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors",
            "--video-vae-path", models / "vae/ltx-2.5-video-vae-conv-bf16.safetensors",
            "--audio-vae-path", models / "vae/ltx-2.5-audio-vae-bf16.safetensors",
            "--spatial-upsampler-path", models / "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"]
    head = models / "model_patches/ltx-2.5-duration-head-bf16.safetensors"
    if head.exists():
        args += ["--duration-head-path", head]
    if transformer == "nvfp4":  # an 18.7 GB file read by Blackwell's FP4 kernels, with its own quantizer
        args[args.index("--transformer-path") + 1] = models / "diffusion_models/ltx-2.5-22b-distilled-transformer-nvfp4.safetensors"
        args += ["--quantization", "nvfp4-prequant"]
        return [str(item) for item in args]
    args += ["--quantization", quant] if quant else []
    return [str(item) for item in args]


def ltx_command(spec, prompt, seed, height, width, length, out, image):
    """The official distilled pipeline, run exactly the way LTX Studio runs it (media.py's ltx_command)."""
    models = Path(spec["repo"]) / "models" / "ltx-2.5"
    cmd = [str(spec["python"]), "-m", "ltx_pipelines.distilled",
           *model_args(models, str(spec.get("transformer") or "bf16"), str(spec.get("quant") or "fp8-cast")),
           "--prompt", prompt, "--seed", str(seed), "--height", str(height), "--width", str(width),
           "--offload", str(spec.get("offload") or "disk"), "--output-path", str(out)]
    if LENGTHS.get(str(length)):
        cmd += ["--num-frames", str(LENGTHS[length])]
    if image:
        cmd += ["--image", str(image), "0", "1.0"]
    return cmd


def snap64(value):
    """A size the model likes: the nearest multiple of 64, never smaller than 256."""
    return max(256, int(round(value / 64)) * 64)


def image_size(path):
    """A picture's (width, height) read from its header (PNG/JPEG/WebP); None when we can't tell —
    this process has no image library, and only the proportions matter here."""
    try:
        with open(path, "rb") as source:
            head = source.read(40)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:2] == b"\xff\xd8":  # JPEG: walk the markers to the first start-of-frame
                source.seek(2)
                while True:
                    marker = source.read(2)
                    if len(marker) < 2 or marker[0] != 0xFF:
                        return None
                    if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
                        fields = source.read(7)  # length(2), precision(1), height(2), width(2)
                        return int.from_bytes(fields[5:7], "big"), int.from_bytes(fields[3:5], "big")
                    step = int.from_bytes(source.read(2), "big")
                    source.seek(step - 2, 1)
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                if head[12:16] == b"VP8X":
                    return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
                if head[12:16] == b"VP8L":
                    bits = int.from_bytes(head[21:25], "little")
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                if head[12:16] == b"VP8 ":  # lossy: the frame header carries width/height as 16-bit values
                    source.seek(26)
                    pair = source.read(4)
                    return int.from_bytes(pair[0:2], "little") & 0x3FFF, int.from_bytes(pair[2:4], "little") & 0x3FFF
    except (OSError, ValueError, IndexError):
        return None
    return None


def shape_from_image(path, quality):
    """Height and width that keep a source picture's proportions at the quality's pixel count."""
    size = image_size(path)
    if not size:
        return None
    width, height = size
    if width <= 0 or height <= 0:
        return None
    scale = (704 * 1280 * quality * quality / (width * height)) ** 0.5
    return snap64(height * scale), snap64(width * scale)


def _enhance(prompt, ctx):
    """The LLM's rewrite of the prompt, or the original with a note when the model can't answer.
    (The turnaround app sends the starting picture to the enhancer too; this box's chat endpoint is text-only.)"""
    try:
        text = "".join(llm.chat_stream([{"role": "user", "content": f"User idea: {prompt}"}], ENHANCE_SYS)).strip()
        text = text.strip('"').strip()
        if len(text) < 20:
            raise UserError("the prompt enhancer returned nothing useful")
        ctx.log(f"enhanced prompt: {text[:160]}")
        return text, ""
    except UserError as error:
        ctx.log(f"enhance skipped: {error}")
        return prompt, f"The prompt enhancer was unavailable ({error}), so your prompt was used as it is."
    except Exception as error:
        ctx.log(f"enhance skipped: {error}")
        return prompt, f"The prompt enhancer was unavailable ({type(error).__name__}: {error}), so your prompt was used as it is."


def wangp_size(tune, shape, quality):
    """The wangp engine's WxH: the env's landscape size turned for portrait, squared for square, times the quality."""
    width, height = (int(v) for v in str(tune["size"]).lower().split("x"))
    if shape == "Portrait 9:16":
        width, height = height, width
    elif shape == "Square 1:1":
        width = height = int((width * height) ** 0.5)
    return f"{max(256, int(width * quality) // 32 * 32)}x{max(256, int(height * quality) // 32 * 32)}"


def run_wangp(job, ctx, tune):
    """The 8 GB path: one video_worker.py process in the WanGP venv writes video.mp4 in the job folder."""
    params = dict(job.get("params") or {})
    spec = (ctx.config.get("runtimes") or {}).get("wangp") or {}
    worker = Path(str(spec.get("workers") or "")) / "video_worker.py"
    if not spec.get("python") or not worker.is_file():
        raise UserError("The wangp engine isn't installed on this box (./install.sh).")
    out = Path(ctx.job_dir) / "video.mp4"
    prompt = str(params.get("prompt") or "")
    inputs = list(params.get("inputs") or [])
    image = None
    if inputs:
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or not Path(str(asset["path"])).is_file():
            raise UserError("The starting picture of this job is gone. Pick it again.")
        image = str(asset["path"])
    note = ""
    if ctx.step is not None:
        ctx.step("enhance" if params.get("enhance") else "encode")
    if params.get("enhance"):
        prompt, note = _enhance(prompt, ctx)
    size = wangp_size(tune, str(params.get("shape") or "Landscape 16:9"), QUALITY.get(str(params.get("quality")), 1.0))
    seconds = min(SECONDS.get(str(params.get("length") or "Auto"), 5.0), float(tune["max_seconds"]))
    seed = int(params.get("seed") if params.get("seed") is not None else -1)
    if seed < 0:
        seed = random.randrange(2 ** 31)
    ctx.log(f"{tune['model']}: {size}, {seconds:g} s, {tune['steps']} steps, seed {seed}{', from a picture' if image else ''}")
    command = [str(spec["python"]), str(worker), "--prompt", prompt, "--out", str(out), "--model", str(tune["model"]),
               "--size", size, "--seconds", str(seconds), "--steps", str(int(tune["steps"])), "--seed", str(seed),
               "--profile", str(tune["profile"])] + (["--image", image] if image else [])
    oneshot.run(ctx, str(tune["model"]), command, oneshot.MarkerStages("video"), cwd=str(worker.parent), timeout=TIMEOUT)
    if not out.is_file():
        raise UserError(oneshot.last_error_line(oneshot.tail_of(ctx)) or "The video step stopped without any output.")
    reuse = {key: params.get(key) for key in ("action", "prompt", "shape", "length", "quality", "seed", "enhance")}
    reuse["inputs"] = inputs
    width, height = (int(v) for v in size.split("x"))
    return [{"kind": "video", "path": str(out), "prompt": prompt, "params": dict(reuse),
             "meta": {"model": str(tune["model"]), "action": str(params.get("action") or "generate"),
                      "size": {"width": width, "height": height}, "length": params.get("length"),
                      "quality": params.get("quality"), "seed_used": seed, "steps": int(tune["steps"]),
                      "enhanced": prompt != params.get("prompt"), "note": note}}]


def run(job, ctx):
    """One video job: the optional rewrite, then the env's engine writing video.mp4 in the job folder."""
    tune = tuning(ctx.config)
    if tune["engine"] == "wangp":
        return run_wangp(job, ctx, tune)
    params = dict(job.get("params") or {})
    spec = ltx_runtime(ctx)
    models = Path(spec["repo"]) / "models" / "ltx-2.5"
    if not models.is_dir():
        raise UserError(f"The LTX models aren't on this machine (expected in {models}).")
    out = Path(ctx.job_dir) / "video.mp4"
    prompt = str(params.get("prompt") or "")
    inputs = list(params.get("inputs") or [])
    image = None
    if inputs:
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or not Path(str(asset["path"])).is_file():
            raise UserError("The starting picture of this job is gone. Pick it again.")
        image = str(asset["path"])
    quality = QUALITY.get(str(params.get("quality")), 1.0)
    note = ""
    if ctx.step is not None:
        ctx.step("enhance" if params.get("enhance") else "encode")
    ctx.progress("enhance" if params.get("enhance") else "encode", 0.0)
    if params.get("enhance"):
        prompt, note = _enhance(prompt, ctx)
    size = shape_from_image(image, quality) if image else None
    if size is None:
        shape_h, shape_w = SHAPES.get(str(params.get("shape")), SHAPES["Landscape 16:9"])
        height, width = snap64(shape_h * quality), snap64(shape_w * quality)
        if image:
            ctx.log("the starting picture's size couldn't be read; using the shape's proportions")
    else:
        height, width = size
    seed = int(params.get("seed") if params.get("seed") is not None else -1)
    if seed < 0:
        seed = random.randrange(2 ** 31)
    ctx.log(f"{MODEL}: {height}x{width}, {params.get('length')}, seed {seed}"
           f"{', from a picture' if image else ''}")
    command = ltx_command(spec, prompt, seed, height, width, str(params.get("length") or "Auto"), out, image)
    oneshot.run(ctx, MODEL, command, oneshot.VideoStages(bool(params.get("enhance"))),
                cwd=spec["repo"], env={"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}, timeout=TIMEOUT)
    if not out.is_file():
        raise UserError(oneshot.last_error_line(oneshot.tail_of(ctx)) or "The video step stopped without any output.")

    reuse = {key: params.get(key) for key in ("action", "prompt", "shape", "length", "quality", "seed", "enhance")}
    reuse["inputs"] = inputs
    return [{"kind": "video", "path": str(out), "prompt": prompt, "params": dict(reuse),
             "meta": {"model": MODEL, "action": str(params.get("action") or "generate"),
                      "size": {"width": width, "height": height}, "length": params.get("length"),
                      "quality": params.get("quality"), "seed_used": seed,
                      "enhanced": prompt != params.get("prompt"), "note": note}}]
