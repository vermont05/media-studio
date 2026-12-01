"""Video posters: one ffmpeg frame at 1 s (frame 0 for a short clip) as data/assets/<id>.poster.jpg.

The poster makes library tiles, job-tray thumbs and the detail panel show a picture instead of a bare
player. make() runs when a video asset is registered (jobs.register_outputs and uploads); backfill()
fills in posters for videos registered before posters existed, on a background thread at startup.
No ffmpeg on the box (or a file ffmpeg can't read): make() quietly answers None, and the UI keeps its
plain player. meta.poster stores the poster path.
"""
import shutil
import subprocess
import threading
from pathlib import Path

from . import db

POSTER_WIDTH = 480   # tiles are small; a 480 px wide jpg is a few tens of KB
FFMPEG_TIMEOUT = 60


def _duration(ffprobe, path):
    """Clip length in seconds (ffprobe), 0.0 when it can't be read."""
    try:
        answer = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                                 "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=30)
        return max(0.0, float(answer.stdout.strip()))
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return 0.0


def make(config, asset):
    """The poster file for a video asset (id/kind/path), or None. meta.poster is set on success."""
    if str(asset.get("kind") or "") != "video":
        return None
    tool = shutil.which("ffmpeg")
    if not tool:
        return None
    source = Path(str(asset.get("path") or ""))
    if not source.is_file():
        return None
    asset_id = str(asset.get("id") or "")
    target = Path(config["assets_dir"]) / f"{asset_id}.poster.jpg"
    ffprobe = shutil.which("ffprobe")
    seconds = _duration(ffprobe, source) if ffprobe else 0.0
    at = "0" if seconds and seconds <= 1.2 else "1"   # frame 0 for a clip too short for a 1 s seek
    command = [tool, "-v", "error", "-y", "-ss", at, "-i", str(source),
               "-map", "0:v:0", "-frames:v", "1", "-vf", f"scale={POSTER_WIDTH}:-2",
               "-q:v", "3", str(target)]
    try:
        answer = subprocess.run(command, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        target.unlink(missing_ok=True)
        return None
    if answer.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        return None
    meta = dict(asset.get("meta") or {})
    meta["poster"] = str(target)
    db.update_asset(asset_id, meta=meta)
    return str(target)


def backfill(config):
    """Posters for every video asset that predates them; runs on a background thread at startup."""
    try:
        for asset in db.list_assets(kind="video", limit=1000000):
            if (asset.get("meta") or {}).get("poster"):
                continue
            make(config, asset)
    except Exception:
        pass  # a backfill that dies leaves plain players, not a broken box


def start(config):
    """Kick the backfill thread (daemon: it dies with the server)."""
    thread = threading.Thread(target=backfill, args=(config,), daemon=True, name="poster-backfill")
    thread.start()
    return thread
