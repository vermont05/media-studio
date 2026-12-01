"""One-shot GPU jobs: LTX, the swap worker and the 3D workers each load their own models in their own
process, so they can't live on a runner. The residency manager hands the GPU over to them alone
(exclusive()), their whole output goes into the job log, and their stage lines drive the job's progress.

Ported from the turnaround app's media.py: VideoStages (the LTX pipeline's own log), MarkerStages (a
worker's "[swap] STAGE ..." lines), the free-VRAM floor, and last meaningful line on a failure.
"""
import os
import re
import subprocess
import time
from pathlib import Path

from . import probe
from .errors import UserError

STAGES = ("enhance", "encode", "draft", "upscale", "refine", "decode", "save")  # the distilled LTX pipeline, in order
_FRACTION = re.compile(r"(\d+)\s*/\s*(\d+)")
STAGE_SECONDS = 2.0        # a progress bar prints hundreds of lines a second; report at most this often
DEFAULT_TIMEOUT = 3600     # a swap or 3D job is stopped past this
DEFAULT_MIN_FREE_VRAM_MIB = 8000


def last_error_line(text):
    """The line worth showing from a failed step's output: the last one that mentions an error, else the last line."""
    lines = [line.strip() for line in text.replace("\r", "\n").splitlines() if line.strip()]
    for line in reversed(lines):
        if "Error" in line or "error" in line:
            return line[:300]
    return lines[-1][:300] if lines else "The step failed without any output."


def fraction(text):
    """The last n/m in a line as (0..1, "n/m"), or None: a progress bar prints several, and the last is the newest."""
    match = None
    for match in _FRACTION.finditer(text):
        pass
    if not match or int(match.group(2)) == 0:
        return None
    done, total = int(match.group(1)), int(match.group(2))
    return min(done, total) / total, f"{min(done, total)}/{total}"


class VideoStages:
    """Which stage a log line of ltx_pipelines.distilled belongs to, and the latest n/m fraction in it. Stages only
    move forward, so a stray line from an earlier stage can't make a job look like it started over.
    .name is the current stage's canonical step name (the module manifest's steps use the same words)."""

    def __init__(self, enhance):
        self.stages = [stage for stage in STAGES if stage != "enhance" or enhance]
        self.index = 0
        self.detail = ""
        self.progress = None
        self.loops = 0

    @property
    def name(self):
        return self.stages[self.index]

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
                parts = fraction(line.split("|")[-1])
                if parts:
                    self.go(self.stages[self.index], parts[1], parts[0])

    @property
    def stage(self):
        return " ".join(part for part in (self.stages[self.index], self.detail) if part)


class MarkerStages:
    """Which stage a swap or 3D job is in, from the worker's own marker lines ("[swap] STAGE ...", "[3d] progress ...").
    The stage name comes from the last STAGE marker; a progress line adds its text and the newest n/m in it, replacing
    the progress text of the previous line. A tqdm bar sharing the line is read by the same search."""

    def __init__(self, prefix):
        self.prefix = f"[{prefix}] "
        self.stage = ""
        self.name = ""  # the last STAGE marker's own text: the job's current step name
        self.progress = None

    def feed(self, line):
        if self.prefix not in line:
            return
        msg = line[line.rindex(self.prefix) + len(self.prefix):]
        if msg.startswith("STAGE"):
            self.name = msg[5:].strip()
            self.stage, self.progress = self.name, None
        elif msg.startswith("progress"):
            text = msg[8:].strip()
            parts = fraction(text)
            self.progress = parts[0] if parts else None
            self.stage = f"{self.stage.split(' — ')[0]} — {text}" if self.stage else text


def min_free_vram_mib(config):
    """The box's VRAM floor for a one-shot job (box.toml's min_free_vram_mib)."""
    try:
        return int((config or {}).get("min_free_vram_mib") or DEFAULT_MIN_FREE_VRAM_MIB)
    except (TypeError, ValueError):
        return DEFAULT_MIN_FREE_VRAM_MIB


def require_vram(config):
    """Stop a job that would find the GPU busy: the same check the turnaround app makes before a 3D run."""
    free = probe.free_vram_mib()
    if free is None:
        return  # a box with no GPU measured: the command itself will say what's wrong
    floor = min_free_vram_mib(config)
    if free < floor:
        raise UserError(f"Only {free / 1024:.1f} GiB of VRAM is free and this needs about {floor / 1024:.0f} GiB. "
                        "Stop whatever is using the GPU, such as a running generation, then try again.")


def step_error(ctx, title, code):
    """Why a worker step stopped: its last meaningful log line, or the bare exit code when it said nothing."""
    tail = tail_of(ctx)
    return last_error_line(tail) if tail.strip() else f"{title} stopped (exit {code}) without any output."


def tail_of(ctx, size=8000):
    """The end of this job's log: where a failed command's reason lives."""
    try:
        return (Path(ctx.job_dir) / "job.log").read_text(errors="replace")[-size:]
    except OSError:
        return ""


_children = {}  # job id -> the Popen of its running one-shot command, so cancel can kill it


def kill(job_id):
    """Stop a running one-shot worker (swap, 3D, LTX): the user cancelled its job."""
    process = _children.get(str(job_id))
    if process is not None and process.poll() is None:
        process.kill()


def run_command(cmd, ctx, stages, cwd=None, env=None, timeout=DEFAULT_TIMEOUT):
    """One one-shot command: its output is appended to the job log as it arrives, the stage tracker turns those
    lines into ctx.progress (and the job's current step, via ctx.step), and a job past `timeout` is stopped.
    Raises UserError when it exits non-zero; a killed child (cancel) lands there too."""
    require_vram(ctx.config)
    command = [str(item) for item in cmd]
    job_id = str((ctx.job or {}).get("id") or "")
    started = time.time()
    log_path = Path(ctx.job_dir) / "job.log"
    with open(log_path, "a") as log:
        log.write(f"\n$ {' '.join(command)}\n")
        log.flush()
        last = 0.0
        child_env = {**os.environ, **((getattr(ctx, "config", None) or {}).get("process_env") or {}),
                     "PYTHONUNBUFFERED": "1", **(env or {})}  # the workers print their markers as they go
        process = subprocess.Popen(command, cwd=str(cwd) if cwd else None, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, bufsize=1, env=child_env)
        _children[job_id] = process
        try:
            for line in process.stdout:
                log.write(line)
                log.flush()
                stages.feed(line.rstrip())
                now = time.time()
                if now - started > timeout:
                    process.kill()
                    process.wait()
                    raise UserError(f"The job ran past the {int(timeout) // 60} minute limit and was stopped.")
                if now - last >= STAGE_SECONDS:  # a progress bar prints hundreds of lines a second
                    last = now
                    name = getattr(stages, "name", "")
                    detail = stages.stage or ""
                    if name and detail.startswith(name):
                        detail = detail[len(name):].strip(" —")
                    report = getattr(ctx, "step", None)
                    if name and report is not None:
                        report(name, detail=detail or None, fraction=stages.progress)
                    ctx.progress(stages.stage or "working", stages.progress or 0.0)
            code = process.wait()
        finally:
            _children.pop(job_id, None)
    if code != 0:
        raise UserError(step_error(ctx, title_of(command), code))
    return code


def title_of(command):
    """A short name for a command in a message: its script name without the .py."""
    for item in reversed(command):
        suffix = Path(item).suffix.lower()
        if suffix in (".py", ".js", ".sh"):
            return Path(item).stem
    return command[0]


def run(ctx, label, cmd, stages, cwd=None, env=None, timeout=DEFAULT_TIMEOUT):
    """The whole one-shot job: the residency manager frees the GPU for it and refuses intent loads while it runs,
    the command's output streams into the job log, and its total seconds land in timings as oneshot->done."""
    label = str(label)
    started = time.time()
    ctx.log(f"{label}: {' '.join(str(item) for item in cmd)}")
    residency = getattr(ctx, "residency", None)
    if residency is not None:
        with residency.exclusive(label):
            code = run_command(cmd, ctx, stages, cwd=cwd, env=env, timeout=timeout)
    else:
        code = run_command(cmd, ctx, stages, cwd=cwd, env=env, timeout=timeout)
    seconds = round(time.time() - started, 3)
    ctx.db.insert_timing(box=ctx.config["name"], model=label, runtime="oneshot", from_state="oneshot",
                         to_state="done", seconds=seconds, vram_mib=0, ram_mib=0, ts=time.time())
    ctx.log(f"{label}: done in {seconds:.1f}s")
    return code
