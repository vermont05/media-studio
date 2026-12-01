"""The swap module: the person (or dog, or robot) in a clip is replaced by the character of a picture,
keeping the motion and the background. It runs engines/wangp/workers/swap_worker.py in the WanGP venv as a
one-shot job. How hard it works comes from the env file's [swap] table (env/<gpu>.toml): working size, steps,
step-distill LoRA and memory profile. The 16 GB card runs 832x480 / 20 steps; the 8 GB AMD card 640x368 / 6 steps.

The side-by-side ORIGINAL | SWAPPED video is built with ffmpeg afterwards; a missing comparison is a note,
never a failed swap.
"""
import shutil
import subprocess
from pathlib import Path

from studio import oneshot
from studio.errors import UserError

MODEL = "wan2.2-animate-swap"
SWAP_WORKER = "swap_worker.py"
SWAP_LENGTHS = {"2 s": 2.0, "4 s": 4.0, "6 s": 6.0}  # seconds of video the swap worker trims to
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")  # what a swap job takes as its source clip
MAX_TARGET = 100  # "person", "the dog": what the swap worker is told to look for
MAX_PROMPT = 1000
TIMEOUT = 3600


def _form(body):
    """The form as the module wants it: validated, defaults filled in (this is what Reuse refills)."""
    target = str(body.get("target") or "").strip()[:MAX_TARGET] or "person"
    length = str(body.get("length") or "4 s")
    if length not in SWAP_LENGTHS:
        raise UserError("That swap length isn't known.")
    prompt = str(body.get("prompt") or "").strip()[:MAX_PROMPT]  # how the new character should act; the worker has its own default
    return {"target": target, "length": length, "prompt": prompt}


def create(action, body, ctx):
    """swap needs exactly one clip and one character picture from the library."""
    if action != "swap":
        raise UserError(f"swap has no action {action}.")
    form = _form(body)
    inputs = list(body.get("inputs") or [])
    kinds = []
    for item in inputs:
        asset = ctx.db.get_asset(item)
        if asset is None:
            raise UserError("Every input must be an asset that's in the library.")
        kinds.append(asset["kind"])
    if "video" not in kinds or "image" not in kinds:
        raise UserError("Swap needs two inputs: a video (the source) and an image (the new character).")
    if len(inputs) != 2:
        raise UserError("Swap takes exactly two inputs: the source video and the character picture.")
    source = ctx.db.get_asset(inputs[kinds.index("video")])
    if Path(str(source["path"])).suffix.lower() not in VIDEO_SUFFIXES:
        raise UserError("The source clip must be a .mp4, .mov or .webm.")
    form["inputs"] = inputs
    form["video"] = source["id"]
    form["character"] = inputs[kinds.index("image")]
    return form


TUNING = {"size": "832x480", "steps": 20, "lora": "", "profile": 4}   # the 16 GB defaults; env/<gpu>.toml [swap] overrides


def tuning(config):
    """The env file's [swap] table over the 16 GB defaults."""
    return {**TUNING, **(config.get("swap") if isinstance(config.get("swap"), dict) else {})}


def workers_dir(ctx):
    """engines/wangp/workers: our scripts that drive WanGP."""
    workers = Path(str((ctx.config.get("runtimes") or {}).get("wangp", {}).get("workers") or "")).expanduser()
    if not (workers / SWAP_WORKER).is_file():
        raise UserError(f"The swap worker isn't in {workers}. Run ./install.sh to set up the wangp engine.")
    return workers


def swap_command(wan_python, worker, video, image, out, params, tune=None):
    """The swap worker's command line: the clip, the character, the length, and this GPU's tuning."""
    tune = tune or TUNING
    cmd = [str(wan_python), str(worker), "--video", str(video), "--image", str(image), "--out", str(out),
           "--target", str(params.get("target") or "person"),
           "--seconds", str(SWAP_LENGTHS.get(str(params.get("length")), 4.0)),
           "--size", str(tune["size"]), "--steps", str(int(tune["steps"])), "--profile", str(tune["profile"])]
    if tune.get("lora"):
        cmd += ["--lora", str(tune["lora"])]
    prompt = str(params.get("prompt") or "").strip()
    if prompt:
        cmd += ["--prompt", prompt]  # without one the worker describes the swap itself
    return cmd


def make_compare(src, result, out):
    """Side-by-side ORIGINAL | SWAPPED video (same length/fps as the result), as LTX Studio builds it with ffmpeg.
    Returns the file, or None if it couldn't be made: a missing comparison never fails the swap itself."""
    label = "drawtext=text='{}':x=20:y=20:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.5"
    try:
        import av  # PyAV: the result's real frame rate and frame count, so both halves line up
        stream = av.open(str(result)).streams.video[0]
        fps, frames = float(stream.average_rate), stream.frames
    except Exception:
        fps, frames = 24.0, 10000  # a video PyAV can't read is compared at the pipeline's own defaults
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    # Labelled first; an ffmpeg built without drawtext (em680's static build) gets the same video without labels.
    for left, right in ((f",{label.format('ORIGINAL')}", f",{label.format('SWAPPED')}"), ("", "")):
        filter_ = (f"[0:v]fps={fps},scale=-2:480,trim=end_frame={frames},setpts=PTS-STARTPTS{left}[a];"
                   f"[1:v]scale=-2:480{right}[b];[a][b]hstack=inputs=2")
        done = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-i", str(result),
                               "-filter_complex", filter_, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                               "-crf", "18", str(out)], capture_output=True)
        if done.returncode == 0 and out.is_file():
            return out
    return None


def run(job, ctx):
    """One swap job: the worker replaces the target in the copied clip, then the side-by-side video is built from it."""
    params = dict(job.get("params") or {})
    spec = (ctx.config.get("runtimes") or {}).get("wangp")
    if not spec or not spec.get("python"):
        raise UserError("The wangp engine isn't installed on this box (./install.sh).")
    workers = workers_dir(ctx)
    video = ctx.db.get_asset(params.get("video") or "")
    character = ctx.db.get_asset(params.get("character") or "")
    if video is None or character is None or not Path(str(video["path"])).is_file() or not Path(str(character["path"])).is_file():
        raise UserError("The video or the character picture of this job is gone. Pick them again.")
    job_dir = Path(ctx.job_dir)
    source = job_dir / f"input{Path(str(video['path'])).suffix.lower()}"  # the copied clip keeps its extension
    portrait = job_dir / "character.png"
    shutil.copyfile(str(video["path"]), source)
    shutil.copyfile(str(character["path"]), portrait)
    out = job_dir / "swap.mp4"
    if ctx.step is not None:
        ctx.step("load")
    ctx.progress("starting", 0.0)
    tune = tuning(ctx.config)
    command = swap_command(spec["python"], workers / SWAP_WORKER, source, portrait, out, params, tune)
    oneshot.run(ctx, MODEL, command, oneshot.MarkerStages("swap"), cwd=workers, timeout=TIMEOUT)
    if not out.is_file():
        raise UserError(oneshot.last_error_line(oneshot.tail_of(ctx)) or "The swap step produced no video.")

    if ctx.step is not None:
        ctx.step("compare")
    ctx.progress("making the side-by-side video", 0.95)
    compare = make_compare(source, out, job_dir / "compare.mp4")
    note = None if compare else "The side-by-side video couldn't be made; the swap is there on its own."
    reuse = {"action": "swap", "target": params.get("target"), "length": params.get("length"),
             "prompt": params.get("prompt"), "inputs": list(params.get("inputs") or [])}
    outputs = [{"kind": "video", "path": str(out), "prompt": str(params.get("prompt") or "").strip(),
                "params": dict(reuse), "meta": {"model": MODEL, "label": "Swapped",
                                                "target": params.get("target"), "seconds": params.get("length"),
                                                "size": tune["size"], "steps": tune["steps"], "lora": tune.get("lora") or None,
                                                "note": note}}]
    if compare:
        outputs.append({"kind": "video", "path": str(compare), "prompt": str(params.get("prompt") or "").strip(),
                        "params": dict(reuse), "tags": ["compare"],
                        "meta": {"model": MODEL, "label": "Original vs swapped", "note": note}})
    return outputs
