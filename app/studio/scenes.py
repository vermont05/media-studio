"""Scenes (the Flow scenebuilder, core): ffmpeg does the cuts, the queue does the export.

export(job, ctx) concatenates the scene's clips — trims applied with the trim/atrim filters, so timestamps
never fight — into one re-encoded h264/aac mp4. extract_frame() pulls one frame out of a clip with ffmpeg
into a new image asset (the "Extend" handoff). Runs on the worker thread / request threads: no GPU, no residency.
"""
import shutil
import subprocess
import time
from pathlib import Path

from . import db, jobs
from .errors import UserError

FFMPEG_TIMEOUT = 900


def ffmpeg():
    """The ffmpeg binary, or a plain word about it: scenes are ffmpeg-only, so this is the module's real need."""
    tool = shutil.which("ffmpeg")
    if not tool:
        raise UserError("ffmpeg isn't on this box, so scenes can't cut or join video.")
    return tool


def clip_path(asset_id):
    """A scene clip as a video asset whose file is on disk: (asset, path)."""
    asset = db.get_asset(str(asset_id))
    if asset is None:
        raise UserError(f"The scene clip {asset_id} isn't in the library.")
    path = Path(str(asset["path"]))
    if asset["kind"] != "video" or not path.is_file():
        raise UserError(f"The scene clip {asset_id} is not a video that's on this box.")
    return asset, path


def trim_bounds(clip):
    """(trim_in, trim_out) of one clip entry, as floats; out 0 means "to the end"."""
    try:
        trim_in = float(clip.get("trim_in") or 0)
        trim_out = float(clip.get("trim_out") or 0)
    except (TypeError, ValueError):
        raise UserError("Clip trims must be numbers of seconds (0 = the whole clip).")
    if trim_in < 0 or trim_out < 0:
        raise UserError("Clip trims can't be negative.")
    return trim_in, trim_out


def has_audio(path):
    """Does this clip have an audio stream (ffprobe), so the concat filter promises only what exists."""
    probe = shutil.which("ffprobe")
    if not probe:
        return True
    try:
        answer = subprocess.run([probe, "-v", "error", "-select_streams", "a", "-show_entries",
                                 "stream=index", "-of", "csv=p=0", str(path)],
                                capture_output=True, text=True, timeout=30)
        return bool(answer.stdout.strip())
    except (subprocess.TimeoutExpired, OSError):
        return True


def export(job, ctx):
    """The scene export job: concatenate the job's clips (trims applied) into one h264/aac mp4.
    params = {scene, clips: [{asset, trim_in, trim_out}]} with inputs = the clip ids (the parents)."""
    tool = ffmpeg()
    params = job.get("params") or {}
    clips = list(params.get("clips") or [])
    if len(clips) < 2:
        raise UserError("A scene export needs at least two clips.")
    if ctx.step is not None:
        ctx.step("Collect clips")
    paths = [clip_path(clip.get("asset"))[1] for clip in clips]
    audios = [has_audio(path) for path in paths]
    silent = not all(audios)

    command = [tool, "-v", "error", "-y"]
    for path in paths:
        command += ["-i", str(path)]
    if silent:  # clips without sound get one shared silence, so concat's a=1 promise holds for all of them
        command += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
        silent_index = len(paths)
    out = Path(ctx.job_dir) / "scene.mp4"

    filters, joins = [], []
    for index, clip in enumerate(clips):
        trim_in, trim_out = trim_bounds(clip)
        video = f"[{index}:v]trim=start={trim_in}:end={trim_out},setpts=PTS-STARTPTS[v{index}]"
        filters.append(video)
        if audios[index]:
            filters.append(f"[{index}:a]atrim=start={trim_in}:end={trim_out},asetpts=PTS-STARTPTS[a{index}]")
            joins.append(f"[v{index}][a{index}]")
        else:
            filters.append(f"[{silent_index}:a]atrim=start={trim_in}:end={trim_out},asetpts=PTS-STARTPTS[a{index}]")
            joins.append(f"[v{index}][a{index}]")
    graph = ";".join(filters) + f";{''.join(joins)}concat=n={len(clips)}:v=1:a=1[v][a]"
    command += ["-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(out)]

    ctx.log(f"concat {len(clips)} clip(s) -> {out.name}")
    if ctx.step is not None:
        ctx.step("Encode", detail=f"{len(clips)} clip(s)")
    ctx.progress("concat", 0.0)
    answer = subprocess.run(command, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT, cwd=str(ctx.job_dir))
    if answer.returncode != 0 or not out.is_file():
        raise UserError(f"ffmpeg stopped the export: {(answer.stderr or '').strip()[-300:] or f'exit {answer.returncode}'}")
    ctx.progress("concat", 1.0)
    # The clip carries the scene's human name (the job's prompt, which lives in the job's params);
    # params.scene stays the scene id.
    name = str(params.get("prompt") or job.get("prompt") or params.get("scene") or "scene")
    scene_id = str(params.get("scene") or "scene")
    return [{"kind": "video", "path": str(out), "prompt": name,
             "params": {"action": "export", "scene": scene_id, "clips": clips,
                        "inputs": list(params.get("inputs") or [])},
             "meta": {"label": name, "clips": len(clips)}}]


def extract_frame(config, asset_id, at="last"):
    """The clip's first or last frame as a new image asset (parent = the clip): the scenes' Extend handoff.
    The position comes from ffprobe; -sseof can miss on short clips, so we seek to a measured second."""
    tool = ffmpeg()
    if str(at) not in ("first", "last"):
        raise UserError("A frame is 'first' or 'last'.")
    asset, path = clip_path(asset_id)
    position = 0.0
    probe = shutil.which("ffprobe")
    if probe and at == "last":
        try:
            answer = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                                     "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=30)
            position = max(0.0, float(answer.stdout.strip()) - 0.1)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            position = 0.0
    asset_id_new = f"{jobs.new_id(f'frame {asset_id} {at}', '-f')}-f"
    target = Path(config["assets_dir"]) / f"{asset_id_new}.jpg"
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [tool, "-v", "error", "-y", "-i", str(path), "-ss", str(position),
               "-map", "0:v:0", "-frames:v", "1", "-q:v", "2", str(target)]
    answer = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if answer.returncode != 0 or not target.is_file():
        target.unlink(missing_ok=True)
        raise UserError(f"ffmpeg took no frame from {asset_id}: {(answer.stderr or '').strip()[-200:]}")
    return db.insert_asset({"id": asset_id_new, "kind": "image",
                            "path": str(target), "created": time.time(),
                            "prompt": f"{str(at)} frame of {asset_id}",
                            "params": {"source": "scene frame", "clip": asset_id, "at": str(at)},
                            "parents": [asset_id], "tags": [], "meta": {"label": f"{at} frame"}})
