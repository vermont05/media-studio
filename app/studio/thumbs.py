"""Mesh thumbnails: every mesh asset gets a CPU-rendered picture (engines/hunyuan3d/workers/mesh_thumb.py), so library tiles
show what the model is instead of a grey cube.

make() renders data/assets/<id>.thumb.png (3/4 view) and <id>.views.png (front/left/back/right) and stores
their paths in meta.thumb / meta.views. It runs with a python that has trimesh: box.toml [thumbs] python,
else the hunyuan3d runtime's python. Registering a mesh queues it on one background thread (a 400k-face
model takes ~2-5 s; jobs never wait on it); backfill() queues meshes that predate thumbnails at startup.
"""
import queue
import subprocess
import threading
from pathlib import Path

from . import db

RENDER_TIMEOUT = 300
_queue = queue.Queue()
_started = {"thread": None}


def _python(config):
    """The interpreter that has trimesh: [thumbs] python, else the hunyuan3d runtime's, else None."""
    explicit = str((config.get("thumbs") or {}).get("python") or "")
    if explicit and Path(explicit).is_file():
        return explicit
    runtime = str((config.get("runtimes") or {}).get("hunyuan3d", {}).get("python") or "")
    return runtime if runtime and Path(runtime).is_file() else None


def make(config, asset):
    """Render the thumbnails now (blocking). Returns the thumb path or None; meta.thumb/views set on success."""
    if str(asset.get("kind") or "") != "mesh":
        return None
    python = _python(config)
    source = Path(str(asset.get("path") or ""))
    if python is None or not source.is_file():
        return None
    asset_id = str(asset.get("id") or "")
    thumb = Path(config["assets_dir"]) / f"{asset_id}.thumb.png"
    views = Path(config["assets_dir"]) / f"{asset_id}.views.png"
    script = Path(config["repo"]) / "engines" / "hunyuan3d" / "workers" / "mesh_thumb.py"
    try:
        answer = subprocess.run([python, "-I", str(script), str(source), str(thumb), "--views", str(views)],
                                capture_output=True, text=True, timeout=RENDER_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if answer.returncode != 0 or not thumb.is_file():
        return None
    fresh = db.get_asset(asset_id) or asset   # re-read: the user may have tagged it while it rendered
    meta = dict(fresh.get("meta") or {})
    meta["thumb"] = str(thumb)
    if views.is_file():
        meta["views"] = str(views)
    db.update_asset(asset_id, meta=meta)
    return str(thumb)


def _worker(config):
    while True:
        asset = _queue.get()
        try:
            make(config, asset)
        except Exception:
            pass  # a model that can't be rendered keeps the cube icon


_obj_lock = threading.Lock()


def obj_zip(config, asset):
    """The mesh asset as an OBJ ZIP (engines/hunyuan3d/workers/obj_zip.py), built on first request and kept next to the GLB until the
    GLB changes. Returns the path, or None when no python with trimesh is configured or the conversion failed."""
    python = _python(config)
    source = Path(str(asset["path"]))
    if python is None or not source.is_file():
        return None
    target = source.with_name(f"{asset['id']}.obj.zip")
    with _obj_lock:   # one conversion at a time: a 1M-face model takes a while and plenty of RAM
        if not target.is_file() or target.stat().st_mtime < source.stat().st_mtime:
            script = Path(__file__).resolve().parents[2] / "engines" / "hunyuan3d" / "workers" / "obj_zip.py"
            try:
                subprocess.run([python, "-I", str(script), str(source), str(target)], capture_output=True, timeout=RENDER_TIMEOUT * 2)
            except (subprocess.TimeoutExpired, OSError):
                return None
    return target if target.is_file() else None


def turn(config, asset, degrees):
    """Rotate the mesh's GLB in place about the vertical axis (engines/hunyuan3d/workers/turn_glb.py, on this python): the
    turn is baked into the vertices, the textures are kept, and the model comes back with smooth vertex
    normals. True when the file was rewritten; False with no python with trimesh, a non-GLB file, or a
    script that failed — a model whose file can't be read keeps the file it had."""
    python = _python(config)
    source = Path(str(asset.get("path") or ""))
    if python is None or source.suffix.lower() != ".glb" or not source.is_file():
        return False
    script = Path(config["repo"]) / "engines" / "hunyuan3d" / "workers" / "turn_glb.py"
    try:
        answer = subprocess.run([python, "-I", str(script), str(source), str(int(degrees))],
                                capture_output=True, text=True, timeout=RENDER_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return False
    return answer.returncode == 0


def queue_make(config, asset):
    """Render in the background: jobs and uploads must not wait for a thumbnail."""
    if str(asset.get("kind") or "") != "mesh":
        return
    if _started["thread"] is None:
        _started["thread"] = threading.Thread(target=_worker, args=(config,), daemon=True, name="mesh-thumbs")
        _started["thread"].start()
    _queue.put(dict(asset))


def start(config):
    """Queue every mesh that has no thumbnail yet (startup backfill)."""
    try:
        for asset in db.list_assets(kind="mesh", limit=1000000):
            if not (asset.get("meta") or {}).get("thumb"):
                queue_make(config, asset)
    except Exception:
        pass
