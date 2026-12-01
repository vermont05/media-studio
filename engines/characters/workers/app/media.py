"""Media jobs: LTX Studio's prompt/image -> video, video -> character swap, and photo/views -> 3D object, as jobs of
this app.

Each job gets one folder media/<id>/ holding meta.json, job.log and its outputs. The worker thread in server.py runs
one job at a time, so the GPU never gets two jobs at once.
Nothing is imported from ltx-studio at runtime: its settings are copied below and read from the same environment.
"""
import base64
import io
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from PIL import Image

APP = Path(__file__).resolve().parent
ROOT = APP.parent
MEDIA = ROOT / "media"
WORK = ROOT / "work"
HOME = Path.home()
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

LTX_REPO = Path(os.environ.get("TURNAROUND_LTX_DIR", HOME / "LTX-2"))  # holds the models and the venv the pipeline runs in
MODELS = LTX_REPO / "models" / "ltx-2.5"
PY = str(LTX_REPO / ".venv" / "bin" / "python")
# Memory mode for a 16 GB GPU + 28 GB RAM box; set these in the launcher on another machine (see em680/start.sh).
OFFLOAD = os.environ.get("LTX_OFFLOAD", "disk")  # cpu = weights in RAM (needs RAM), disk = streamed from NVMe (~5 GB RAM)
QUANT = os.environ.get("LTX_QUANT", "fp8-cast")
TRANSFORMER = os.environ.get("LTX_TRANSFORMER", "bf16")  # "bf16" (42 GB file) or "nvfp4" (18.7 GB, Blackwell kernels)
SHAPES = {"Landscape 16:9": (704, 1280), "Portrait 9:16": (1280, 704), "Square 1:1": (960, 960)}
LENGTHS = {"Auto": None, "3 s": 73, "5 s": 121, "8 s": 193}  # frame counts the distilled pipeline is happy with
QUALITY = {"Fast (half res)": 0.5, "Standard": 1.0}

# Swap and 3D-object jobs run LTX Studio's worker scripts in place (TURNAROUND_MEDIA_WORKERS on another machine).
WORKERS = Path(os.environ.get("TURNAROUND_MEDIA_WORKERS", HOME / "ltx-studio" / "swap"))
SWAP_WORKER, OBJ3D_WORKER, MV_SHAPE_WORKER = WORKERS / "swap_worker.py", WORKERS / "obj3d_worker.py", WORKERS / "mv_shape_worker.py"
SWAP_LENGTHS = {"2 s": 2.0, "4 s": 4.0, "6 s": 6.0}  # seconds of video the swap worker trims to
ENGINES3D = ("hunyuan", "trellis")  # the obj3d_worker --engine values
TEXTURES3D = {"supratex": "supratex", "default": "default", "none": None}  # the job's texture choice -> --texturer (None = --no-texture)
OWN_PAINTER = {"hunyuan": "Hunyuan3D Paint", "trellis": "TRELLIS texture"}  # each engine's own texture painter, named in the UI
MV_SIDES = ("front", "left", "back", "right")  # a views job's sides, in the workers' flag names
MAX_TARGET = 100  # "person", "the dog": what the swap worker is told to look for
MAX_SWAP_PROMPT, MAX_OBJECT_NAME = 1000, 60
MEDIA_TIMEOUT = int(os.environ.get("TURNAROUND_MEDIA_TIMEOUT", 3600))  # a swap or 3D job is stopped past this

QWEN_URL = os.environ.get("QWEN_URL", "http://192.168.86.70:8900/v1/chat/completions")
QWEN_MODEL = os.environ.get("QWEN_MODEL", "Qwen3.8 Flash Next")
ENHANCE_SYS = (
    "You write prompts for the LTX-2.5 text/image-to-video model, which generates video WITH audio. "
    "Rewrite the user's idea as ONE flowing paragraph (80-180 words), present tense, chronological. "
    "Describe: the subject and their appearance, the action as it unfolds, the setting, lighting and mood, "
    "camera framing and movement, and the sounds (ambience, effects; any spoken dialogue in quotes with the "
    "speaker's voice/tone). Be concrete and visual; no lists, no headings, no camera jargon overload, "
    "no text overlays. If an image is provided it is the FIRST FRAME: describe it faithfully and then what "
    "happens next. Keep everything the user asked for. Output only the prompt."
)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")  # what a video job can start from
VIDEO_SUFFIXES = (".mp4", ".mov", ".webm")  # what a swap job takes as its source clip
UPLOAD_SUFFIXES = IMAGE_SUFFIXES + VIDEO_SUFFIXES  # what the upload route keeps
SERVE_SUFFIXES = (".mp4", ".png", ".jpg", ".webp", ".glb", ".log")  # what media/<id>/<file> will serve

MAX_PROMPT = 2000
LTX_TIMEOUT = int(os.environ.get("TURNAROUND_LTX_TIMEOUT", 3600))
MIN_FREE_VRAM_MIB = int(os.environ.get("TURNAROUND_MIN_FREE_VRAM_MIB", 8000))
STAGE_SECONDS = 2.0  # meta is refreshed from the log at most this often, so a busy log doesn't mean busy writes
server = None  # server.py binds itself here (media.attach) so both share one UserError class and one VRAM check
meta_lock = threading.Lock()


def attach(app):
    """Bind the app's server module. Imported at import time by server.py, so importing it back here would be circular."""
    global server
    server = app


def read_meta(job_dir):
    try:
        return json.loads((job_dir / "meta.json").read_text())
    except (OSError, ValueError):
        return {}


def update_meta(job_dir, **fields):
    """Fields added to a job's meta.json, written as one file so a reader never sees half of it."""
    with meta_lock:
        meta = read_meta(job_dir)
        meta.update(fields)
        temp = job_dir / "meta.json.tmp"
        temp.write_text(json.dumps(meta, indent=2))
        temp.replace(job_dir / "meta.json")


def job_name(prompt):
    """A folder name for a new job: time + a slug of the prompt, e.g. 20261110-221500-dog-jumping."""
    base = f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z0-9]+', '-', (prompt or '').lower()).strip('-')[:40]}".strip("-")
    name, suffix = base, 2
    while (MEDIA / name).exists():  # two jobs from the same prompt in the same second keep both
        name, suffix = f"{base}-{suffix}", suffix + 1
    return name


def create_video(body, uploads_dir):
    """Validate a video request and queue it. Returns {"job": id}; the worker in server.py picks it up."""
    prompt = str(body.get("prompt") or "").strip()[:MAX_PROMPT]
    if not prompt:
        raise server.UserError("Type a prompt first.")
    shape, length, quality = str(body.get("shape", "Landscape 16:9")), str(body.get("length", "Auto")), str(body.get("quality", "Standard"))
    if shape not in SHAPES:
        raise server.UserError("That video shape isn't known.")
    if length not in LENGTHS:
        raise server.UserError("That video length isn't known.")
    if quality not in QUALITY:
        raise server.UserError("That video quality isn't known.")
    try:  # -1, null and an empty field all mean "pick one for me"
        seed = int(body.get("seed"))
    except (TypeError, ValueError):
        seed = -1
    image = None
    upload_id = str(body.get("image") or "")
    if upload_id:
        folder = uploads_dir / upload_id
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
            raise server.UserError("That upload has expired. Pick the picture again.")
        uploaded = next((path for path in sorted(folder.glob("upload.*")) if path.suffix in IMAGE_SUFFIXES), None)
        if uploaded is None:
            raise server.UserError("That upload isn't a picture. A video needs a picture to start from.")
        image = uploaded

    job_dir = MEDIA / job_name(prompt)
    job_dir.mkdir(parents=True)
    if image:
        shutil.copyfile(image, job_dir / "input.png")
    params = {"prompt": prompt, "shape": shape, "length": length, "quality": quality, "enhance": bool(body.get("enhance", True)),
              "seed": seed, "image": bool(image)}
    update_meta(job_dir, kind="video", status="queued", stage=None, progress=None, created=time.time(), params=params,
                prompt_used=None, outputs=[], error=None, seconds=None)
    return {"job": job_dir.name}


def upload_file(uploads_dir, value, suffixes, what):
    """One uploaded file, found by the upload id a job asks for and checked to be of type `what` (a "picture" or a
    "video"): an upload folder holds one file, upload.<ext>, and expires with work/."""
    upload_id = str(value or "")
    folder = uploads_dir / upload_id
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id) or not folder.is_dir():
        raise server.UserError(f"That upload has expired. Pick the {what} again.")
    found = next((path for path in sorted(folder.glob("upload.*")) if path.suffix in suffixes), None)
    if found is None:
        raise server.UserError(f"That upload isn't a {what}.")
    return found


def create_swap(body, uploads_dir=WORK):
    """Validate a swap request and queue it: the person in a video is replaced by the character of a picture.
    Returns {"job": id}. Both inputs are copied into the job folder, so the job keeps what it was made from."""
    video = upload_file(uploads_dir, body.get("video"), VIDEO_SUFFIXES, "video")
    image = upload_file(uploads_dir, body.get("image"), IMAGE_SUFFIXES, "picture")
    target = str(body.get("target") or "").strip()[:MAX_TARGET] or "person"  # what the worker is told to look for
    length = str(body.get("length", "4 s"))
    if length not in SWAP_LENGTHS:
        raise server.UserError("That swap length isn't known.")
    prompt = str(body.get("prompt") or "").strip()[:MAX_SWAP_PROMPT]  # how the new character should act; the worker has its own default
    job_dir = MEDIA / job_name(prompt or target)
    job_dir.mkdir(parents=True)
    shutil.copyfile(video, job_dir / f"input{video.suffix}")
    shutil.copyfile(image, job_dir / "character.png")
    params = {"target": target, "length": length, "prompt": prompt, "video": video.suffix}
    update_meta(job_dir, kind="swap", status="queued", stage=None, progress=None, created=time.time(), params=params,
                prompt_used=None, outputs=[], error=None, seconds=None)
    return {"job": job_dir.name}


def create_object(body, uploads_dir=WORK):
    """Validate an image -> 3D request and queue it. Returns {"job": id}. Two modes: one photo (an engine and a texture
    choice, like LTX Studio's make3d), or a set of object views (front plus more, textured by SUPRA-Tex, like
    make3d_mv). The chosen pictures are copied into the job folder, so the job keeps what it was made from."""
    name = str(body.get("name") or "").strip()[:MAX_OBJECT_NAME]
    views = {side: upload_file(uploads_dir, body.get(side), IMAGE_SUFFIXES, "picture")
             for side in MV_SIDES if body.get(side)}
    if views:  # views mode: several pictures of one object, so shape and texture read every side
        if "front" not in views:
            raise server.UserError("Add at least the Front view (plus one or more of Left / Back / Right).")
        if len(views) < 2:
            raise server.UserError("Add at least one more view (Left, Back or Right). With only one picture, use One photo mode.")
        params = {"mode": "views", "views": [side for side in MV_SIDES if side in views], "texture": bool(body.get("texture", True)),
                  "fast": bool(body.get("fast")), "name": name}
    else:  # one photo mode
        engine = str(body.get("engine", "hunyuan"))
        if engine not in ENGINES3D:
            raise server.UserError("That 3D method isn't known.")
        texture = str(body.get("texture", "supratex"))
        if texture not in TEXTURES3D:
            raise server.UserError("That texture option isn't known.")
        image = upload_file(uploads_dir, body.get("image"), IMAGE_SUFFIXES, "picture")
        params = {"mode": "photo", "engine": engine, "texture": texture, "name": name,
                  "painter": OWN_PAINTER[engine] if texture == "default" else ("SUPRA-Tex" if texture == "supratex" else None)}
    job_dir = MEDIA / job_name(name or "object")
    job_dir.mkdir(parents=True)
    if views:
        for side, path in views.items():
            shutil.copyfile(path, job_dir / f"{side}.png")
    else:
        shutil.copyfile(image, job_dir / "input.png")
    update_meta(job_dir, kind="object", status="queued", stage=None, progress=None, created=time.time(), params=params,
                prompt_used=None, outputs=[], error=None, seconds=None)
    return {"job": job_dir.name}


def snap64(x):
    """A size the model likes: the nearest multiple of 64, never smaller than 256."""
    return max(256, int(round(x / 64)) * 64)


def shape_from_image(path, quality):
    """Height and width that keep a source picture's proportions at the quality's pixel count."""
    w, h = Image.open(path).size
    scale = (704 * 1280 * quality * quality / (w * h)) ** 0.5
    return snap64(h * scale), snap64(w * scale)


def model_args():
    """The model files the distilled pipeline needs, as CLI arguments."""
    args = ["--transformer-path", MODELS / "diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors",
            "--text-encoder-path", MODELS / "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors",
            "--video-vae-path", MODELS / "vae/ltx-2.5-video-vae-conv-bf16.safetensors",
            "--audio-vae-path", MODELS / "vae/ltx-2.5-audio-vae-bf16.safetensors",
            "--spatial-upsampler-path", MODELS / "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"]
    head = MODELS / "model_patches/ltx-2.5-duration-head-bf16.safetensors"
    if head.exists():
        args += ["--duration-head-path", head]
    if TRANSFORMER == "nvfp4":  # an 18.7 GB file read by Blackwell's FP4 kernels, with its own quantizer
        args[args.index("--transformer-path") + 1] = MODELS / "diffusion_models/ltx-2.5-22b-distilled-transformer-nvfp4.safetensors"
        args += ["--quantization", "nvfp4-prequant"]
        return [str(arg) for arg in args]
    args += ["--quantization", QUANT] if QUANT else []
    return [str(arg) for arg in args]


def ltx_command(prompt, seed, height, width, length, out, image):
    """The official distilled pipeline, run exactly the way LTX Studio runs it."""
    cmd = [PY, "-m", "ltx_pipelines.distilled", *model_args(), "--prompt", prompt, "--seed", str(seed),
           "--height", str(height), "--width", str(width), "--offload", OFFLOAD, "--output-path", str(out)]
    if LENGTHS[length]:
        cmd += ["--num-frames", str(LENGTHS[length])]
    if image:
        cmd += ["--image", str(image), "0", "1.0"]
    return cmd


def swap_command(job_dir, params):
    """The swap worker, run exactly the way LTX Studio's swap() runs it: the video and character picture in the job
    folder, swap.mp4 out."""
    video = next(job_dir.glob("input.*"))  # the copied clip keeps the upload's extension
    cmd = [str(server.WAN_PYTHON), str(SWAP_WORKER), "--video", str(video), "--image", str(job_dir / "character.png"),
           "--out", str(job_dir / "swap.mp4"), "--target", str(params.get("target") or "person"),
           "--seconds", str(SWAP_LENGTHS.get(str(params.get("length")), 4.0))]
    prompt = str(params.get("prompt") or "").strip()
    if prompt:
        cmd += ["--prompt", prompt]  # without one the worker describes the swap itself
    return cmd


def object_commands(job_dir, params):
    """The steps that build model.glb, same commands as LTX Studio's make3d() / make3d_mv(): one photo is a single
    obj3d_worker run; views are mv_shape_worker first, then SUPRA-Tex painting that mesh from all sides. Each step is
    (key, title, command, output file), the shape and cutouts kept in the job's work/ subfolder."""
    out = job_dir / "model.glb"
    name = str(params.get("name") or "object")
    if params.get("mode") != "views":
        texturer = TEXTURES3D.get(str(params.get("texture", "supratex")), "supratex")
        cmd = [str(server.WAN_PYTHON), str(OBJ3D_WORKER), "--image", str(job_dir / "input.png"), "--out", str(out),
               "--engine", str(params.get("engine", "hunyuan")), "--name", name]
        if texturer is None:
            cmd.append("--no-texture")
        elif texturer != "default":
            cmd += ["--texturer", texturer]
        return [("model", "Building the 3D model", cmd, out)]
    work, cut = job_dir / "work", job_dir / "work" / "cutouts"
    shape = work / "shape.glb"
    sides = [side for side in MV_SIDES if side in (params.get("views") or [])]
    shape_cmd = [str(server.HUNYUAN_PYTHON), str(MV_SHAPE_WORKER), "--out", str(shape), "--save-cutouts", str(cut)]
    for side in sides:
        shape_cmd += [f"--{side}", str(job_dir / f"{side}.png")]
    if params.get("fast"):
        shape_cmd.append("--fast")
    steps = [("shape", f"Building the shape from {', '.join(sides)} (Hunyuan3D-2mv)", shape_cmd, shape)]
    if params.get("texture"):
        tex_cmd = [str(server.WAN_PYTHON), str(OBJ3D_WORKER), "--mesh", str(shape), "--image", str(cut / "front.png"),
                   "--out", str(out), "--name", name]
        for side in ("left", "back", "right"):  # SUPRA-Tex projects each side that was drawn
            if side in sides:
                tex_cmd += [f"--{side}", str(cut / f"{side}.png")]
        steps.append(("texture", "Painting it from every view (SUPRA-Tex)", tex_cmd, out))
    return steps


def enhance_with_qwen(prompt, image):
    """The user's idea rewritten as a detailed LTX prompt by the local Qwen server (LTX's Gemma encoder still encodes it)."""
    content = f"User idea: {prompt}"
    if image:
        picture = Image.open(image).convert("RGB")
        picture.thumbnail((1024, 1024))
        buffer = io.BytesIO()
        picture.save(buffer, "JPEG", quality=90)
        content = [{"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64.b64encode(buffer.getvalue()).decode()}"}},
                   {"type": "text", "text": content}]
    body = json.dumps({"model": QWEN_MODEL, "messages": [{"role": "system", "content": ENHANCE_SYS}, {"role": "user", "content": content}],
                       "max_tokens": 1500, "temperature": 0.7}).encode()
    request = urllib.request.Request(QWEN_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:
        out = json.load(response)["choices"][0]["message"]["content"].strip()
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip().strip('"')
    if len(out) < 20:
        raise ValueError("the prompt enhancer returned nothing useful")
    return out


STAGES = ("enhance", "encode", "draft", "upscale", "refine", "decode", "save")  # the two-stage distilled pipeline, in order
_FRACTION = re.compile(r"(\d+)\s*/\s*(\d+)")


class VideoStages:
    """Which stage a log line of ltx_pipelines.distilled belongs to, and the latest n/m fraction in it. Stages only move
    forward, so a stray line from an earlier stage can't make a job look like it started over."""

    def __init__(self, enhance):
        self.stages = [stage for stage in STAGES if stage != "enhance" or enhance]
        self.index = 0
        self.detail = ""
        self.progress = None
        self.loops = 0

    def go(self, stage, detail="", frac=None):
        if stage not in self.stages:
            return
        index = self.stages.index(stage)
        if index < self.index:
            return
        if index > self.index:  # a new stage starts with an empty bar: a fraction belongs to the stage it came from
            self.detail, self.progress = "", None
        self.index = index
        if detail:
            self.detail = detail
        if frac is not None:
            self.progress = max(0.0, min(1.0, frac))

    def feed(self, line):
        if "prompt_encoder" in line:
            self.go("encode")
        elif "Running denoising loop" in line:
            self.loops += 1
            self.go("refine" if self.loops > 1 else "draft")
        elif "video_upsampler" in line:
            self.go("upscale")
        elif "video_decoder" in line or "audio_decoder" in line:
            self.go("decode")
        elif "Video saved" in line:
            self.go("save")
        elif "Building transformer" in line:
            self.go("refine" if self.loops else "draft")
        elif "it/s]" in line or "s/it]" in line:  # a tqdm line of the current denoising loop
            if self.stages[self.index] in ("draft", "refine"):
                parts = self.fraction(line.split("|")[-1])
                if parts:
                    self.go(self.stages[self.index], parts[1], parts[0])

    @property
    def stage(self):
        return " ".join(part for part in (self.stages[self.index], self.detail) if part)

    @staticmethod
    def fraction(text):
        """The last n/m in a line as (0..1, "n/m"), or None: a progress bar prints several, and the last is the newest."""
        match = None
        for match in _FRACTION.finditer(text):
            pass
        if not match or int(match.group(2)) == 0:
            return None
        done, total = int(match.group(1)), int(match.group(2))
        return min(done, total) / total, f"{min(done, total)}/{total}"


class MarkerStages:
    """Which stage a swap or 3D job is in, from the worker's own marker lines ("[swap] STAGE ...", "[3d] progress ...").
    The stage name comes from the last STAGE marker; a progress line adds its text and the newest n/m in it, replacing
    the progress text of the previous line. A tqdm bar sharing the line is read by the same search."""

    def __init__(self, prefix):
        self.prefix = f"[{prefix}] "
        self.stage = ""
        self.progress = None

    def feed(self, line):
        if self.prefix not in line:
            return
        msg = line[line.rindex(self.prefix) + len(self.prefix):]
        if msg.startswith("STAGE"):
            self.stage, self.progress = msg[5:].strip(), None
        elif msg.startswith("progress"):
            text = msg[8:].strip()
            parts = VideoStages.fraction(text)
            self.progress = parts[0] if parts else None
            self.stage = f"{self.stage.split(' — ')[0]} — {text}" if self.stage else text


def flush(job_dir, stage, progress, started):
    """meta.json refreshed from the running log: which stage, how far into it, and how long the job has run."""
    update_meta(job_dir, stage=stage, progress=progress, seconds=round(time.time() - started, 1))


def stream_command(command, job_dir, log_path, stages, started, timeout=MEDIA_TIMEOUT):
    """One worker command: its output is appended to job.log, meta.json follows the worker's stage markers at most every
    STAGE_SECONDS, and a job that runs past `timeout` is stopped. Returns the exit code."""
    with open(log_path, "a") as log:
        log.write(f"\n$ {' '.join(map(str, command))}\n")
        log.flush()
        last = 0.0
        env = {**os.environ, "PYTHONUNBUFFERED": "1"}  # the workers print their markers as they go
        process = subprocess.Popen(command, cwd=WORKERS, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in process.stdout:
            log.write(line)
            log.flush()
            stages.feed(line.rstrip())
            now = time.time()
            if now - started > timeout:
                process.kill()
                raise server.UserError(f"The job ran past the {timeout // 60} minute limit and was stopped.")
            if now - last >= STAGE_SECONDS:  # a progress bar prints hundreds of lines a second
                last = now
                flush(job_dir, stages.stage, stages.progress, started)
        return process.wait()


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
    filter_ = (f"[0:v]fps={fps},scale=-2:480,trim=end_frame={frames},setpts=PTS-STARTPTS,{label.format('ORIGINAL')}[a];"
               f"[1:v]scale=-2:480,{label.format('SWAPPED')}[b];[a][b]hstack=inputs=2")
    done = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-i", str(result), "-filter_complex", filter_,
                           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", str(out)], capture_output=True)
    return out if done.returncode == 0 and out.is_file() else None


def require_vram():
    """Stop a job that would find the GPU busy: the same check server.process() makes before a 3D run."""
    free = server.free_vram_mib()
    if free < MIN_FREE_VRAM_MIB:
        raise server.UserError(f"Only {free / 1024:.1f} GiB of VRAM is free and this needs about {MIN_FREE_VRAM_MIB / 1024:.0f} GiB. "
                               "Stop whatever is using the GPU, such as basalt, then generate again.")


def run_video(job_dir, meta):
    """One video job: optional Qwen rewrite, then the LTX CLI writing video.mp4 in the job folder."""
    params = meta.get("params") or {}
    log_path, out = job_dir / "job.log", job_dir / "video.mp4"
    started = time.time()
    try:
        require_vram()
        if not MODELS.is_dir():
            raise server.UserError(f"The LTX models aren't on this machine (expected in {MODELS}).")
        prompt = str(params.get("prompt") or "")
        image = job_dir / "input.png" if params.get("image") else None
        if image and not image.is_file():
            raise server.UserError("The starting picture of this job is gone. Pick it again.")
        quality = QUALITY.get(str(params.get("quality")), 1.0)
        stages = VideoStages(params.get("enhance", True))
        update_meta(job_dir, status="running")
        note = None
        if params.get("enhance"):
            stages.go("enhance")
            flush(job_dir, stages.stage, None, started)
            try:
                prompt = enhance_with_qwen(prompt, image)
            except Exception as error:  # the enhancer is a bonus: the raw prompt makes a video too
                note = f"The prompt enhancer was unavailable ({type(error).__name__}: {error}), so your prompt was used as it is."
        if image:
            height, width = shape_from_image(image, quality)
        else:
            shape_h, shape_w = SHAPES.get(str(params.get("shape")), SHAPES["Landscape 16:9"])
            height, width = snap64(shape_h * quality), snap64(shape_w * quality)
        try:
            seed = int(params.get("seed"))
        except (TypeError, ValueError):
            seed = -1
        if seed < 0:
            seed = random.randrange(2**31)
        update_meta(job_dir, prompt_used=prompt, note=note, seed_used=seed, size={"width": width, "height": height})
        stages.go("encode", "starting")
        flush(job_dir, stages.stage, None, started)
        command = ltx_command(prompt, seed, height, width, str(params.get("length", "Auto")), out, image)
        env = {**os.environ, "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}
        with open(log_path, "a") as log:
            log.write(f"\n$ {' '.join(command)}\n")
            log.flush()
            last = 0.0
            process = subprocess.Popen(command, cwd=LTX_REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in process.stdout:
                log.write(line)
                log.flush()
                stages.feed(line.rstrip())
                now = time.time()
                if now - started > LTX_TIMEOUT:
                    process.kill()
                    raise server.UserError(f"The video ran past the {LTX_TIMEOUT // 60} minute limit and was stopped.")
                if now - last >= STAGE_SECONDS:  # a progress bar prints hundreds of lines a second
                    last = now
                    flush(job_dir, stages.stage, stages.progress, started)
            code = process.wait()
        seconds = round(time.time() - started, 1)
        tail = log_path.read_text(errors="replace")[-8000:]
        if code != 0 or not out.is_file():
            update_meta(job_dir, status="failed", stage=None, progress=None, seconds=seconds, outputs=[], note=note,
                        error=server.last_error_line(tail) if tail.strip() else f"The video step stopped (exit {code}) without any output.")
            return
        update_meta(job_dir, status="done", stage=None, progress=None, seconds=seconds, outputs=["video.mp4"], error=None, note=note)
    except server.UserError as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1), error=str(error))
    except Exception as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1),
                    error=f"{type(error).__name__}: {error}"[:300])


def run_swap(job_dir, meta):
    """One swap job: the worker replaces the target in the copied clip, then the side-by-side video is built from it.
    A failed comparison is a note, not a failed job."""
    params = meta.get("params") or {}
    log_path, out = job_dir / "job.log", job_dir / "swap.mp4"
    started = time.time()
    try:
        require_vram()
        video = next(job_dir.glob("input.*"), None)
        if not video or not (job_dir / "character.png").is_file():
            raise server.UserError("The video or the character picture of this job is gone. Pick them again.")
        update_meta(job_dir, status="running")
        stages = MarkerStages("swap")
        flush(job_dir, "starting", None, started)
        code = stream_command(swap_command(job_dir, params), job_dir, log_path, stages, started)
        if code != 0 or not out.is_file():
            raise server.UserError(step_error(log_path, "The swap step", code))
        flush(job_dir, "making the side-by-side video", None, started)
        compare = make_compare(video, out, job_dir / "compare.mp4")
        seconds = round(time.time() - started, 1)
        outputs = ["compare.mp4", "swap.mp4"] if compare else ["swap.mp4"]
        note = None if compare else "The side-by-side video couldn't be made; the swap is there on its own."
        update_meta(job_dir, status="done", stage=None, progress=None, seconds=seconds, outputs=outputs, error=None, note=note)
    except server.UserError as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1), error=str(error))
    except Exception as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1),
                    error=f"{type(error).__name__}: {error}"[:300])


def step_error(log_path, title, code):
    """Why a worker step stopped: its last meaningful log line, or the bare exit code when it said nothing."""
    tail = log_path.read_text(errors="replace")[-8000:]
    return server.last_error_line(tail) if tail.strip() else f"{title} stopped (exit {code}) without any output."


def run_object(job_dir, meta):
    """One 3D-object job: the steps object_commands() builds, run in order, writing model.glb. A views job keeps its
    shape and cutouts in work/; without a texture the bare shape is the result, as LTX Studio copies it."""
    params = meta.get("params") or {}
    log_path, out = job_dir / "job.log", job_dir / "model.glb"
    started = time.time()
    try:
        require_vram()
        sources = [job_dir / f"{side}.png" for side in (params.get("views") or [])] if params.get("mode") == "views" else [job_dir / "input.png"]
        missing = [path.name for path in sources if not path.is_file()]
        if missing:
            raise server.UserError(f"The pictures this job was made from are gone ({', '.join(missing)}). Pick them again.")
        steps = object_commands(job_dir, params)
        if params.get("mode") == "views":
            (job_dir / "work").mkdir(exist_ok=True)
        update_meta(job_dir, status="running")
        stages = MarkerStages("3d")  # reads STAGE/progress markers; the shape step's own DONE is no marker it follows, so it isn't the job's end
        for key, title, command, result in steps:
            flush(job_dir, title, None, started)
            code = stream_command(command, job_dir, log_path, stages, started)
            if code != 0 or not Path(result).is_file():
                raise server.UserError(step_error(log_path, title, code))
            if key == "shape" and not params.get("texture"):
                shutil.copyfile(result, out)
        update_meta(job_dir, status="done", stage=None, progress=None, seconds=round(time.time() - started, 1),
                    outputs=["model.glb"], error=None)
    except server.UserError as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1), error=str(error))
    except Exception as error:
        update_meta(job_dir, status="failed", stage=None, progress=None, seconds=round(time.time() - started, 1),
                    error=f"{type(error).__name__}: {error}"[:300])


def run(job_dir):
    """A queued media job, run by the server's single worker thread, so the GPU holds one job at a time."""
    meta = read_meta(job_dir)
    kind = meta.get("kind", "video")
    if kind == "video":
        run_video(job_dir, meta)
    elif kind == "swap":
        run_swap(job_dir, meta)
    elif kind == "object":
        run_object(job_dir, meta)
    else:
        update_meta(job_dir, status="failed", stage=None, progress=None, error=f"{kind} jobs aren't supported on this page yet.")


def describe_job(job_dir):
    """One job as the page wants it: where it stands, what it was asked for, and its files as addresses."""
    meta = read_meta(job_dir)
    files = [{"name": path.name, "url": f"media/{job_dir.name}/{path.name}?v={int(path.stat().st_mtime)}"}  # a rebuilt file gets a new address, so pages don't show a stale copy
             for path in sorted(job_dir.iterdir()) if path.is_file() and path.name != "meta.json" and path.suffix in SERVE_SUFFIXES]
    return {"id": job_dir.name, "kind": meta.get("kind", "video"), "status": meta.get("status", "failed"), "stage": meta.get("stage"),
            "progress": meta.get("progress"), "created": meta.get("created") or job_dir.stat().st_mtime, "params": meta.get("params", {}),
            "prompt_used": meta.get("prompt_used"), "error": meta.get("error"), "seconds": meta.get("seconds"),
            "seed_used": meta.get("seed_used"), "size": meta.get("size"), "notes": [note for note in (meta.get("note"),) if note], "files": files}


def list_jobs():
    jobs = [describe_job(path) for path in MEDIA.iterdir() if path.is_dir() and SAFE_NAME.match(path.name)] if MEDIA.is_dir() else []
    return sorted(jobs, key=lambda job: job["created"], reverse=True)


def save_upload(stream, suffix, length, max_bytes):
    """A raw upload of `length` bytes (the request's Content-Length) copied into work/, in chunks so a 300 MB video
    never sits in memory. Reads exactly that many bytes: browsers keep the connection open, so reading to the end
    would wait forever. Returns the id a job asks for; work/ is cleaned after a day, like the sheet uploads."""
    if not 0 < length <= max_bytes:
        raise server.UserError("No file was received." if length <= 0 else f"That file is larger than {max_bytes // 2**20} MB.")
    upload_id = uuid.uuid4().hex
    folder = WORK / upload_id
    folder.mkdir(parents=True)
    received = 0
    with open(folder / f"upload{suffix}", "wb") as target:
        while received < length:
            chunk = stream.read(min(2**20, length - received))
            if not chunk:
                break
            target.write(chunk)
            received += len(chunk)
    if received < length:   # the browser gave up part way
        shutil.rmtree(folder, ignore_errors=True)
        raise server.UserError("The upload was cut short. Try again.")
    return upload_id


def prepare():
    """Ready for a fresh start. Jobs left queued or running belong to a queue that died with the old process."""
    MEDIA.mkdir(exist_ok=True)
    for path in MEDIA.iterdir():
        if path.is_dir() and read_meta(path).get("status") in ("queued", "running"):
            update_meta(path, status="failed", stage=None, progress=None, error="The server restarted before this finished. Generate it again.")
