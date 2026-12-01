#!/usr/bin/env python3
"""Media Studio core server: the library, the job queue, the module registry, all over HTTP.

Run (from app/):  python3 -m studio.server [--config ../studio.toml] [--port 8091]
No login: anyone who can reach the port can use this box (same rule as the turnaround app).
"""
import argparse
import json
import mimetypes
import re
import shutil
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urllib_error
from urllib.parse import unquote, parse_qs, urlsplit

from . import config as config_mod
from . import capabilities, db, ingredients, jobs, lineage as lineage_mod, llm, modules, probe, residency as residency_mod, scenes as scenes_mod
from . import posters as posters_mod
from . import thumbs as thumbs_mod
from . import voices as voices_mod
from .errors import UserError

MAX_UPLOAD = 500 * 1024 * 1024
MAX_CHAT_BODY = 4 * 60000  # 4x chat.MAX_CHARS: UTF-8 bytes and JSON escapes
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
UI_SUFFIXES = (".html", ".js", ".css", ".svg", ".json")
ASSET_PATCH_FIELDS = {"tags", "favorite", "ingredient_name", "ingredient_type", "project"}
CHAT_ROLES = ("user", "assistant")
CHAT_SYS = "You are a helpful assistant in a media studio, where pictures, music and text become media."
CHAT_MAX_MESSAGES = 60
CHAT_MAX_CHARS = 60000
# What an uploaded suffix means in the library: kind from the file, not from a guess.
KINDS = {"image": (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"),
         "video": (".mp4", ".mov", ".webm", ".mkv"),
         "audio": (".mp3", ".wav", ".m4a", ".flac", ".ogg"),
         "mesh": (".glb", ".gltf", ".obj", ".fbx", ".stl", ".ply"),
         "text": (".txt", ".md", ".json", ".csv")}
MIXAMO_ID = re.compile(r"^[0-9a-f]{32}$")   # a library clip's name: a content id, nothing else

config = None  # set by main(); the handler reads it per request


def mixamo_source(cfg):
    """Where this box reads the Mixamo clip files: box.toml's [services.turnaround] mixamo_dir when the box
    has the clips itself, else the turnaround app's own /mixamo-clips/ route. None with no service at all.
    The clips are private: this box only ever reads them, one validated name at a time."""
    entry = (cfg.get("services") or {}).get("turnaround") or {}
    folder = str(entry.get("mixamo_dir") or "").strip()
    if folder:
        return {"dir": str(Path(folder).expanduser())}
    url = str(entry.get("url") or "").strip()
    return {"url": url} if url else None


def fetch_bytes(url, timeout=60):
    """One GET, as bytes: the proxy's side of the Mixamo library."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read()
    except urllib_error.HTTPError as error:
        raise UserError(f"The turnaround app answered {error.code}.")
    except (urllib_error.URLError, TimeoutError, ConnectionError, OSError) as error:
        raise UserError(f"The turnaround app didn't answer ({getattr(error, 'reason', error)}).")


def kind_for(suffix):
    """The library kind for a file suffix; unknown suffixes are plain files."""
    suffix = suffix.lower()
    for kind, suffixes in KINDS.items():
        if suffix in suffixes:
            return kind
    return "file"


def delete_asset(asset_id, keep_row=False):
    """POST /api/assets/<id>/delete: drop the asset from the library. Its files inside the data folder (the file, the
    mesh thumbnails, the video poster, the OBJ ZIP) move to data/trash/<id>/ with the asset's record, so a mistake can be
    undone by hand; files outside the data folder (a turnaround run's) are left where they are.
    keep_row is the draft sweep's form of the same move: the files go to the trash, the row stays in the library."""
    asset = db.get_asset(asset_id)
    if asset is None:
        raise UserError("That item is already gone.")
    data = Path(config["data_dir"]).resolve()
    trash = data / "trash" / asset_id
    trash.mkdir(parents=True, exist_ok=True)
    meta = asset.get("meta") or {}
    candidates = [asset.get("path"), meta.get("thumb"), meta.get("views"), meta.get("poster")]
    source = Path(str(asset.get("path") or ""))
    candidates.append(source.with_name(f"{asset_id}.obj.zip") if asset.get("path") else None)
    moved = []
    for item in candidates:
        if not item:
            continue
        path = Path(str(item)).resolve()
        if path.is_file() and data in path.parents and trash not in path.parents:
            shutil.move(str(path), str(trash / path.name))
            moved.append(path.name)
    (trash / "asset.json").write_text(json.dumps(asset, indent=1, default=str))
    if not keep_row:
        db.delete_asset(asset_id)
    return {"deleted": asset_id, "moved": moved}


def characters_api():
    """The characters module's api, loaded the way the job runner loads it: the studio's route to the
    turnaround app, which owns the imported runs and their rigs."""
    manifest = modules.manifest_for("characters", config)
    if manifest is None:
        raise UserError("The characters module isn't installed on this box.")
    return modules.load_api(manifest)


def turn_asset(asset_id, body):
    """POST /api/assets/<id>/turn {degrees}: turn a mesh about the vertical axis (+Y) so it faces the front.
    The GLB is rewritten in place (runtimes/turn_glb.py on the thumbnails' python: the turn baked into the
    vertices, the textures kept, smooth vertex normals), its thumbnails are re-rendered, its cached OBJ ZIP
    moves to the trash (it was built from the file as it was), and meta.turned keeps the total. A model the
    turnaround app rigged turns there too — its copy, with its rig set aside, since the rig and its
    animations were built facing the old way."""
    asset = db.get_asset(asset_id)
    if asset is None:
        raise UserError("That item is already gone.")
    if asset.get("kind") != "mesh":
        raise UserError("Only a 3D model can be turned.")
    if Path(str(asset["path"])).suffix.lower() != ".glb":
        raise UserError("Only a .glb model can be turned: the turn is baked into the file itself.")
    try:
        degrees = int((body or {}).get("degrees"))
    except (AttributeError, TypeError, ValueError):
        raise UserError("Turn by 90, 180, or 270 degrees.")
    if degrees not in (90, 180, 270):
        raise UserError("Turn by 90, 180, or 270 degrees.")
    if not thumbs_mod.turn(config, asset, degrees):
        raise UserError("This box can't turn models (no python with trimesh).")
    meta = dict(asset.get("meta") or {})
    meta["turned"] = (int(meta.get("turned") or 0) + degrees) % 360
    moved = []
    cached = Path(str(asset["path"])).with_name(f"{asset_id}.obj.zip")
    if cached.is_file():   # the ZIP holds the model as it was; the next download builds it from the turned file
        trash = Path(config["data_dir"]).resolve() / "trash" / asset_id
        trash.mkdir(parents=True, exist_ok=True)
        shutil.move(str(cached), str(trash / cached.name))
        moved.append(cached.name)
    asset = db.update_asset(asset_id, meta=meta)
    thumbs_mod.queue_make(config, asset)   # the tile and the 4-view strip redraw with the model as it now faces
    note = ""
    run = str(meta.get("turnaround_run") or "")
    if run:   # the run's copy faces the same way now; its rig (built facing the old way) is set aside there
        api = characters_api()
        ctx = modules.make_ctx(config, {"id": asset_id, "module": "characters", "action": "turn"},
                               str(Path(config["data_dir"]) / "turns"), lambda *_: None, lambda *_: None)
        try:
            api.turn_run(ctx, run, api.model_file(asset), degrees)
        except UserError as error:   # the box's own model is turned: the app's copy can be turned by hand
            note = f"The model is turned in this box, but the turnaround app didn't turn its copy ({error})."
    return {"asset": asset, "turned": degrees, "moved": moved, "note": note}


def group_detail(root_id):
    """GET /api/groups/<root>: every asset of one creation, newest first, with the roles it plays
    (start / final / current / draft / kept) and why the rules landed it there — the card's History drawer."""
    members = lineage_mod.group_assets(root_id)
    if not members:
        raise UserError("No such creation.")
    scene_ids = lineage_mod.scene_asset_ids()
    _, verdicts = lineage_mod.plan(members, scene_ids)
    card = lineage_mod.group_card(root_id, scene_ids, members=members)
    items = []
    for asset in reversed(members):
        meta = lineage_mod.meta_of(asset)
        roles = []
        if asset["id"] == card["start"]:
            roles.append("start")
        if asset["id"] == card["final"]:
            roles.append("final")
        if asset["id"] == card["current"]:
            roles.append("current")
        roles.append("draft" if bool(meta.get("draft")) else "kept" if meta.get("keep") else "plain")
        items.append({"asset": asset, "roles": roles, "reason": verdicts[asset["id"]]["reason"]})
    active = [job for job in db.list_jobs(limit=200) if job.get("status") in lineage_mod.ACTIVE_JOB_STATES]
    return {"group": card["group"], "card": card, "assets": items, "draft_days": lineage_mod.draft_days(config),
            "steps": lineage_mod.step_state(members, active)}


def front_view(asset_id, body):
    """POST /api/assets/<id>/front-view: the turnaround app's orthographic front render of a model, with
    its marker suggestions — the stepper's Place points page draws its pins on it. A model with no run
    behind it is imported there first (the same import an auto-rig does), so the pins sit on the model the
    rig will use."""
    asset = db.get_asset(asset_id)
    if asset is None:
        raise UserError("That item is already gone.")
    if asset.get("kind") != "mesh":
        raise UserError("Only a 3D model has a front view.")
    api = characters_api()
    ctx = modules.make_ctx(config, {"id": asset_id, "module": "characters", "action": "front-view"},
                           str(Path(config["data_dir"]) / "turns"), lambda *_: None, lambda *_: None)
    turn = (body or {}).get("turn")
    asset, _run, _file = api.turnaround_mesh(ctx, [asset_id], int(turn) if turn is not None else None)
    return api.front_view(ctx, asset)


QA_CACHE_SECONDS = 8      # a run's quality report is read once per page load, not once per repaint
QA_CACHE_MAX = 200        # a box lists far fewer models than this; the cap is only a guard
_qa_cache = {}            # (run, model file) -> (expires, report): the turnaround app answers the same for every model
_qa_lock = threading.Lock()


def asset_qa(asset_id):
    """GET /api/assets/<id>/qa: the model quality stage's report (the app's model_qa.py: its automatic fixes
    and its checks) for one mesh asset's model, as the app reports it with its run —
    {"asset", "run", "file", "qa": {"build": {fixed, checks, warnings, ok}, "rig": {...}}} or qa null.
    A rigged asset's report is its model's ("rigged/x.glb" is built from "x.glb", and the rig stage's own
    checks are recorded under that same file).
    Everything with nothing to say answers the same way — no run behind the model, the run gone, the app
    down — with qa null: the page shows no line, never an error. Cached briefly, so opening a preview
    with several models costs the app one read."""
    asset = db.get_asset(asset_id)
    if asset is None or asset.get("kind") != "mesh":
        return {"asset": asset_id, "run": "", "file": "", "qa": None}
    meta = asset.get("meta") or {}
    run = str(meta.get("turnaround_run") or "")
    api = characters_api()
    file = api.model_file(asset)   # the app's model file for this asset, rigged subfolder and all
    if not run or not file.endswith(".glb"):
        return {"asset": asset_id, "run": "", "file": "", "qa": None}   # an uploaded model nobody has imported
    # A rigged asset is read fresh: its report grows the rig stage's checks the moment the rig lands, and
    # a preview is opened a handful of times, not repainted. An unrigged model's report never changes.
    fresh = bool(meta.get("rigged"))
    key = (run, file)
    if not fresh:
        with _qa_lock:
            hit = _qa_cache.get(key)
            if hit and hit[0] > time.time():
                return {"asset": asset_id, "run": run, "file": file, "qa": hit[1]}
    ctx = modules.make_ctx(config, {"id": asset_id, "module": "characters", "action": "qa"},
                           str(Path(config["data_dir"]) / "turns"), lambda *_: None, lambda *_: None)
    report = None
    try:
        rows = api.get_json(ctx, "/api/runs", timeout=20).get("runs") or []
    except (UserError, ValueError, OSError, TimeoutError) as error:
        # the app is down (or answered junk): no report today, and nothing to fix on the page
        ctx.log(f"no quality report for run {run}: {error}")
        return {"asset": asset_id, "run": run, "file": file, "qa": None}
    for row in rows:
        if row.get("name") == run:
            report = (row.get("qa") or {}).get(file)
            break
    if not fresh:
        with _qa_lock:
            if len(_qa_cache) >= QA_CACHE_MAX:
                _qa_cache.clear()
            _qa_cache[key] = (time.time() + QA_CACHE_SECONDS, report)
    return {"asset": asset_id, "run": run, "file": file, "qa": report}


def upload_suffix(name):
    """The suffix of an uploaded file, lowercased; '' when the name has none."""
    return Path(str(name)).suffix.lower()


class Handler(BaseHTTPRequestHandler):
    def finish(self):
        """Every request runs on its own thread: close that thread's db connection with it."""
        try:
            super().finish()
        finally:
            db.close()

    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def send_json(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def open_stream(self):
        """Headers of a reply that arrives piece by piece: no Content-Length, so it ends when the connection closes."""
        self.close_connection = True  # sends Connection: close, so curl -N and EventSource know the reply is over
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")  # a proxy in front of the box must not sit on the deltas
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.flush()

    def send_event(self, payload):
        """One Server-Sent Event, flushed as written: the browser shows each delta the moment it lands."""
        self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
        self.wfile.flush()

    def chat(self, body):
        """POST /api/chat: the conversation answered by box.toml's [llm], streamed as data: {"delta"} events.

        It never touches the job queue: this request's own thread opens the upstream stream and forwards
        each delta as it arrives (ThreadingHTTPServer gives every request its own thread).
        """
        messages = body.get("messages") if isinstance(body, dict) else None
        system = (body.get("system") if isinstance(body, dict) else None) or CHAT_SYS
        if not isinstance(messages, list) or not 1 <= len(messages) <= CHAT_MAX_MESSAGES:
            raise UserError(f"Send 1 to {CHAT_MAX_MESSAGES} messages.")
        if not isinstance(system, str):
            raise UserError("The system prompt must be text.")
        total = len(system)
        for message in messages:
            role = message.get("role") if isinstance(message, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if role not in CHAT_ROLES or not isinstance(content, str):
                raise UserError('Each message is {"role": "user" or "assistant", "content": text}.')
            total += len(content)
        if total > CHAT_MAX_CHARS:
            raise UserError(f"Keep the conversation under {CHAT_MAX_CHARS} characters.")
        if llm.before_call and jobs.busy():   # one GPU: the chat model would push out the running job's model
            running = (residency_mod.get().busy_with() or {}).get("label") or "a job"
            raise UserError(f"The GPU is busy with {running}; chat answers once the queue is empty.")
        if llm.before_call:
            residency_mod.get().ensure(llm.MODEL_ID, reason="job")   # unloads the studio model, loads the chat model
        self.open_stream()
        try:
            for delta in llm.chat_stream(messages, system):
                self.send_event({"delta": delta})
        except (BrokenPipeError, ConnectionResetError):
            return  # the browser hung up: the answer was already delivered as far as it cared
        except UserError as error:
            self.send_event({"error": str(error)})
            return
        except urllib_error.HTTPError as error:
            self.send_event({"error": f"The chat model answered {error.code} {error.reason}."})
            return
        except (urllib_error.URLError, TimeoutError, ConnectionError, ValueError, OSError) as error:
            self.send_event({"error": f"The chat model did not answer ({getattr(error, 'reason', error)})."})
            return
        self.send_event({"done": True})

    def save_text_asset(self, body):
        """POST /api/assets/text {text, prompt}: a chat reply (or any text) becomes a text asset."""
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise UserError("Nothing to save: send {text, prompt}.")
        if len(text) > 200000:
            raise UserError("That text is longer than 200000 characters.")
        prompt = str(body.get("prompt") or "")[:2000]
        asset_id = f"{jobs.new_id(prompt or text, '-t')}-t"
        if not SAFE_NAME.match(asset_id):
            raise UserError("That text can't be named as an asset.")
        target = Path(config["assets_dir"]) / f"{asset_id}.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return db.insert_asset({"id": asset_id, "kind": "text", "path": str(target),
                                "created": time.time(), "prompt": prompt,
                                "params": {"source": "chat", "chars": len(text)},
                                "parents": [], "tags": [], "meta": {}})

    def send_file(self, path, start=0, end=None):
        """The file, or bytes start..end of it, so a player can seek (206 + Content-Range for a Range request)."""
        if not path.is_file():
            return self.send_json({"error": "Not found."}, 404)
        size = path.stat().st_size
        length = size if end is None else end - start + 1
        kind = "model/gltf-binary" if path.suffix == ".glb" else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200 if end is None else 206)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if end is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        with open(path, "rb") as source:
            source.seek(start)
            left = length  # copy exactly the bytes promised: copyfileobj's third argument is a chunk size, not a limit
            while left > 0:
                chunk = source.read(min(2 ** 20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def send_bytes(self, data, kind, cache):
        """A reply built in memory (a proxied file) with the cache header its kind deserves."""
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(data)

    def send_mixamo(self, name):
        """GET /api/mixamo/index, /api/mixamo/<id>.json, /api/mixamo/<id>.png: the Mixamo animation library,
        read from the box's own clip folder (box.toml's mixamo_dir) or proxied from the turnaround app, so
        the page talks only to this box. Only a clip's own 32-hex id, or the index, is ever read."""
        if name == "index":
            file, kind, cache = "index.json", "application/json", "public, max-age=300"
        elif MIXAMO_ID.match(Path(name).stem) and Path(name).suffix.lower() in (".json", ".png"):
            file = name
            kind = "application/json" if Path(name).suffix.lower() == ".json" else "image/png"
            cache = "public, max-age=31536000, immutable"   # clip files are content-addressed: they never change
        else:
            raise UserError("A Mixamo clip is 'index' or a 32-character clip id (.json or .png).")
        source = mixamo_source(config)
        if source is None:
            raise UserError("This box has no [services.turnaround] to read the animation library from.")
        if "dir" in source:
            target = Path(source["dir"]) / file
            if not target.is_file():
                raise UserError("That animation file isn't in this box's clip folder.")
            return self.send_bytes(target.read_bytes(), kind, cache)
        return self.send_bytes(fetch_bytes(f"{source['url']}/mixamo-clips/{file}"), kind, cache)

    def byte_range(self, size):
        """The (start, end) a Range header asks for, or None for the whole file."""
        header = self.headers.get("Range", "")
        if not header.startswith("bytes="):
            return None
        first, _, last = header[6:].partition("-")
        try:
            start = int(first) if first else max(0, size - int(last))  # "bytes=-500" is the last 500 bytes
            stop = int(last) if first and last else size - 1
        except ValueError:
            return None
        return (start, stop) if 0 <= start <= stop < size else None

    def safe_file(self, base, parts, suffixes):
        """base/parts, or None unless every part is a plain name (no traversal) with an allowed suffix."""
        if not parts or not all(SAFE_NAME.match(part) for part in parts):
            return None
        target = Path(base).joinpath(*parts)
        return target if target.suffix.lower() in suffixes else None

    def query(self):
        """Query parameters of the current request as single values: ?kind=image&limit=10."""
        params = parse_qs(urlsplit(self.path).query)
        return {key: values[0] for key, values in params.items()}

    def drain(self, length):
        """Read and throw away a request body we are refusing: bytes left unread on a keep-alive
        connection are parsed as the browser's next request line (it pipelines them, Python doesn't)."""
        left = max(0, int(length))
        while left > 0:
            chunk = self.rfile.read(min(left, 2 ** 20))
            if not chunk:
                break
            left -= len(chunk)

    def read_body(self):
        """The whole request body as bytes (JSON endpoints read it, uploads stream it away)."""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise UserError("The request length isn't a number.")
        return self.rfile.read(length), length

    def do_GET(self):
        parts = [unquote(part) for part in self.path.split("?", 1)[0].split("/") if part]
        try:
            if not parts:
                return self.send_file(Path(config["web_dir"]) / "index.html")
            if parts[0] == "web" and len(parts) == 2:
                target = self.safe_file(config["web_dir"], parts[1:], UI_SUFFIXES)
                if target is None:
                    return self.send_json({"error": "Not found."}, 404)
                return self.send_file(target)
            if parts[:2] == ["web", "vendor"] and len(parts) == 3:  # web/vendor/*.js: the 3D viewer's libraries
                target = self.safe_file(Path(config["web_dir"]) / "vendor", parts[2:], UI_SUFFIXES)
                if target is None:
                    return self.send_json({"error": "Not found."}, 404)
                return self.send_file(target)
            if parts[0] == "modules" and len(parts) == 3 and SAFE_NAME.match(parts[1]):
                target = self.safe_file(Path(config["modules_dir"]) / parts[1], parts[2:], UI_SUFFIXES)
                if target is None:
                    return self.send_json({"error": "Not found."}, 404)
                return self.send_file(target)
            if parts == ["api", "box"]:
                probed, catalog = modules.catalog(config)
                return self.send_json({"name": config["name"], "probe": probed, "modules": catalog})
            if parts == ["api", "modules"]:
                return self.send_json(capabilities.describe(config))
            if parts == ["api", "models"]:
                probed = probe.probe(config["data_dir"])
                stats = residency_mod.get().stats()
                stats["vram_total_mib"] = probed["vram_total_mib"]
                free = probe.free_vram_mib()  # live, not the 30 s probe cache: the job panel shows it while loading
                stats["vram_free_mib"] = probed["vram_free_mib"] if free is None else free
                stats["ram_available_mib"], stats["ram_total_mib"] = probe.ram_mib()
                return self.send_json(stats)
            if parts == ["api", "jobs"]:
                query = self.query()
                rows = db.list_jobs(module=query.get("module"), limit=int(query.get("limit", 50)))
                return self.send_json({"jobs": [jobs.decorate(config, row) for row in rows]})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "log":
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That job id isn't a plain name.")
                return self.send_json(jobs.log_tail(config, parts[2], int(self.query().get("after", 0))))
            if len(parts) == 3 and parts[:2] == ["api", "jobs"]:
                job = jobs.decorate(config, db.get_job(parts[2]))
                return self.send_json({"job": job}) if job else self.send_json({"error": "No such job."}, 404)
            if parts == ["api", "assets"]:
                query = self.query()
                if query.get("grouped") == "1":   # one entry per creation, newest creation first
                    return self.send_json({"groups": lineage_mod.grouped(
                        kind=query.get("kind"), project=query.get("project"), q=query.get("q"),
                        limit=int(query.get("limit", 60)), before=query.get("before"),
                        favorite=1 if query.get("favorite") == "1" else None,
                        ingredients=1 if query.get("ingredients") == "1" else None)})
                return self.send_json({"assets": db.list_assets(kind=query.get("kind"), project=query.get("project"),
                                                                 q=query.get("q"), limit=int(query.get("limit", 60)),
                                                                 before=query.get("before"), parent=query.get("parent"),
                                                                 favorite=1 if query.get("favorite") == "1" else None,
                                                                 dismissed=1 if query.get("dismissed") == "1" else None,
                                                                 drafts=1 if query.get("drafts") == "1" else None,
                                                                 ingredients=1 if query.get("ingredients") == "1" else None)})
            if len(parts) == 3 and parts[:2] == ["api", "groups"]:
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That group id isn't a plain name.")
                return self.send_json(group_detail(parts[2]))
            if parts == ["api", "ingredients"]:
                query = self.query()
                return self.send_json({"ingredients": ingredients.list_ingredients(q=query.get("q"))})
            if parts == ["api", "voices"]:   # the Voice tab's saved voices (voice ingredients)
                return self.send_json({"voices": voices_mod.list_voices()})
            if parts[:2] == ["api", "mixamo"] and len(parts) == 3:   # the animation library, proxied from the clips
                return self.send_mixamo(parts[2])
            if parts == ["api", "scenes"]:
                query = self.query()
                return self.send_json({"scenes": db.list_scenes(project=query.get("project"))})
            if len(parts) == 3 and parts[:2] == ["api", "scenes"]:
                scene = db.get_scene(parts[2])
                return self.send_json({"scene": scene}) if scene else self.send_json({"error": "No such scene."}, 404)
            if parts == ["api", "services"]:   # the other apps' addresses the pages link to (the turnaround's marker page)
                services = config.get("services") or {}
                return self.send_json({name: str((entry or {}).get("url") or "") for name, entry in services.items() if isinstance(entry, dict)})
            if len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "qa":   # the model quality report
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That asset id isn't a plain name.")
                return self.send_json(asset_qa(parts[2]))
            if len(parts) == 3 and parts[:2] == ["api", "assets"]:
                asset = db.get_asset(parts[2])
                return self.send_json({"asset": asset}) if asset else self.send_json({"error": "No such asset."}, 404)
            if len(parts) == 2 and parts[0] == "files" and SAFE_NAME.match(parts[1]):
                asset = db.get_asset(parts[1])
                if asset is None:
                    return self.send_json({"error": "No such asset."}, 404)
                for key in ("thumb", "views"):  # a mesh's rendered picture / 4-view strip, 404 until rendered
                    if self.query().get(key) == "1":
                        made = str((asset.get("meta") or {}).get(key) or "")
                        if not made or not Path(made).is_file():
                            return self.send_json({"error": "Not rendered yet."}, 404)
                        return self.send_file(Path(made))
                if self.query().get("format") == "obj":   # a mesh as OBJ + MTL + textures in a ZIP, built once
                    if asset["kind"] != "mesh":
                        return self.send_json({"error": "Only a 3D model can be downloaded as OBJ."}, 400)
                    made = thumbs_mod.obj_zip(config, asset)
                    if made is None:
                        return self.send_json({"error": "This box can't convert models to OBJ (no python with trimesh)."}, 500)
                    return self.send_file(made)
                if self.query().get("poster") == "1":  # the video's poster jpg, 404 when it has none
                    poster = str((asset.get("meta") or {}).get("poster") or "")
                    if not poster:
                        return self.send_json({"error": "This asset has no poster."}, 404)
                    return self.send_file(Path(poster))
                path = Path(asset["path"])
                span = self.byte_range(path.stat().st_size) if path.is_file() else None
                return self.send_file(path, *(span if span else (0, None)))
            return self.send_json({"error": "Not found."}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, TypeError):
            self.send_json({"error": "That request could not be read."}, 400)
        except UserError as error:
            self.send_json({"error": str(error)}, 422)
        except Exception as error:  # same rule as do_POST: a dying request thread must still answer
            self.send_json({"error": f"{type(error).__name__}: {error}"[:300]}, 500)

    def do_POST(self):
        parts = [unquote(part) for part in self.path.split("?", 1)[0].split("/") if part]
        try:
            if parts == ["api", "upload"]:
                return self.send_json({"asset": self.save_upload()})
            if parts == ["api", "voices"]:   # add a saved voice: cut one out of a library clip
                body, _ = self.read_body()
                data = json.loads(body)
                return self.send_json({"voice": voices_mod.make_voice(
                    config, data.get("asset"), str(data.get("name") or ""), str(data.get("ref_text") or ""),
                    data.get("start") or 0, data.get("end") or 0, str(data.get("language") or ""))})
            if parts == ["api", "voices", "design"]:
                body, _ = self.read_body()
                return self.send_json({"voice": voices_mod.design_voice(config, json.loads(body))})
            if len(parts) == 4 and parts[:2] == ["api", "voices"] and parts[2] == "from_output":
                if not SAFE_NAME.match(parts[3]):
                    raise UserError("That asset id isn't a plain name.")
                body, _ = self.read_body()   # the panel posts {name}; a body is always drained here
                data = json.loads(body) if body.strip() else {}
                return self.send_json({"voice": voices_mod.voice_from_output(config, parts[3], str(data.get("name") or ""))})
            if len(parts) == 4 and parts[:2] == ["api", "voices"] and parts[3] == "remove":
                self.read_body()   # the panel posts {}; drain it (see the scenes export note)
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That voice id isn't a plain name.")
                return self.send_json({"voice": voices_mod.remove_voice(parts[2])["id"]})
            if len(parts) == 3 and parts[:2] == ["api", "voices"]:   # rename / fix the transcript
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That voice id isn't a plain name.")
                body, _ = self.read_body()
                data = json.loads(body)
                return self.send_json({"voice": voices_mod.edit_voice(config, parts[2], data.get("name"),
                                                                       data.get("ref_text"), data.get("language"))})
            if parts == ["api", "jobs"]:
                body, _ = self.read_body()
                return self.send_json({"job": jobs.create(config, json.loads(body))})
            if parts == ["api", "intent"]:
                body, _ = self.read_body()
                return self.send_json({"state": self.handle_intent(json.loads(body))})
            if parts == ["api", "chat"]:  # answered here, on this request's own thread: chat never joins the queue
                body, length = self.read_body()
                if length > MAX_CHAT_BODY:
                    return self.send_json({"error": f"Keep the conversation under {CHAT_MAX_CHARS} characters."}, 422)
                return self.chat(json.loads(body))
            if parts == ["api", "assets", "text"]:  # before the /api/assets/<id> patch route: "text" is not an asset id
                body, _ = self.read_body()
                return self.send_json({"asset": self.save_text_asset(json.loads(body))})
            if len(parts) == 4 and parts[:2] == ["api", "models"] and parts[3] in ("unload", "evict"):
                self.read_body()   # drain it: bytes left on a keep-alive socket become the next request line
                manager = residency_mod.get()
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That model id isn't a plain name.")
                state = manager.unload(parts[2]) if parts[3] == "unload" else manager.evict(parts[2])
                return self.send_json({"state": state})
            if len(parts) == 3 and parts[:2] == ["api", "assets"]:
                body, _ = self.read_body()
                return self.send_json({"asset": self.patch_asset(parts[2], json.loads(body))})
            if parts == ["api", "scenes"]:
                body, _ = self.read_body()
                return self.send_json({"scene": self.create_scene(json.loads(body))})
            if parts == ["api", "scenes", "frame"]:  # before /api/scenes/<id>: "frame" is not a scene id
                body, _ = self.read_body()
                body = json.loads(body)
                frame = scenes_mod.extract_frame(config, str(body.get("asset")), str(body.get("at") or "last"))
                return self.send_json({"asset": frame["id"]})
            if len(parts) == 4 and parts[:2] == ["api", "scenes"] and parts[3] in ("export", "delete"):
                self.read_body()   # the UI posts {}; unread bytes on a keep-alive socket corrupt the next request
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That scene id isn't a plain name.")
                if parts[3] == "delete":
                    db.delete_scene(parts[2])
                    return self.send_json({"scene": parts[2]})
                return self.send_json({"job": self.export_scene(parts[2])})
            if len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "delete" and SAFE_NAME.match(parts[2]):
                self.read_body()   # the tile's ✕ posts {}; drain it
                return self.send_json(delete_asset(parts[2]))
            if len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "turn" and SAFE_NAME.match(parts[2]):
                body, _ = self.read_body()
                return self.send_json(turn_asset(parts[2], json.loads(body) if body.strip() else {}))
            if len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] == "front-view" and SAFE_NAME.match(parts[2]):
                body, _ = self.read_body()
                return self.send_json(front_view(parts[2], json.loads(body) if body.strip() else {}))
            if len(parts) == 4 and parts[:2] == ["api", "assets"] and parts[3] in ("keep", "restore") and SAFE_NAME.match(parts[2]):
                if parts[3] == "keep":   # pin it (never drafted, never trashed) or let it go
                    body, _ = self.read_body()
                    data = json.loads(body) if body.strip() else {}
                    return self.send_json({"asset": lineage_mod.set_keep(parts[2], bool(data.get("keep")))})
                self.read_body()   # the drawer's Make current posts {}; drain it
                asset = lineage_mod.restore(parts[2])
                thumbs_mod.queue_make(config, asset)   # its thumbnails are already there: the tile redraws
                return self.send_json({"asset": asset})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "retry":
                self.read_body()   # the tray's Retry posts {}; drain it (see the scenes export note)
                return self.send_json({"job": jobs.retry(config, parts[2])})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "review":
                body, _ = self.read_body()
                job = jobs.review(config, parts[2], str(json.loads(body).get("action") or ""))
                return self.send_json({"job": jobs.decorate(config, job)})
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That job id isn't a plain name.")
                self.read_body()   # the tray's Cancel posts {}; drain it (see the scenes export note)
                job = jobs.cancel(config, parts[2])
                return self.send_json({"job": jobs.decorate(config, job)})
            if len(parts) == 3 and parts[:2] == ["api", "scenes"]:
                if not SAFE_NAME.match(parts[2]):
                    raise UserError("That scene id isn't a plain name.")
                body, _ = self.read_body()
                return self.send_json({"scene": self.update_scene(parts[2], json.loads(body))})
            return self.send_json({"error": "Not found."}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except UserError as error:
            self.send_json({"error": str(error)}, 422)
        except ValueError:
            self.send_json({"error": "That request could not be read."}, 400)
        except Exception as error:  # always answer: a request thread that dies leaves the client hanging
            self.send_json({"error": f"{type(error).__name__}: {error}"[:300]}, 500)

    def handle_intent(self, body):
        """The UI's "I'm about to use this module" signal; the model defaults to the module's first."""
        module_id = str(body.get("module", ""))
        if not SAFE_NAME.match(module_id):
            raise UserError("That module id isn't a plain name.")
        manifest = modules.manifest_for(module_id, config)
        if manifest is None:
            raise UserError(f"Module '{module_id}' isn't installed on this box.")
        model_id = str(body.get("model") or "")
        if not model_id:
            models = manifest.get("models") or []
            if not models:
                raise UserError(f"Module '{module_id}' has no models to load.")
            model_id = str(models[0].get("id") or "")
        if not model_id:
            raise UserError("That model id is empty.")
        return residency_mod.get().intent(module_id, model_id)

    def save_upload(self):
        """Stream the raw body to data/assets in chunks (a 500 MB clip must not sit in memory twice).
        X-Filename names the file, X-Tag (optional) files the asset: comma-separated library tags a module
        panel asked for, so an uploaded GLB shows up in that panel's Results — the panel's own filter."""
        suffix = upload_suffix(unquote(self.headers.get("X-Filename", "")))
        # T23: an optional X-Parent files the upload under an existing asset — how a preview Snapshot
        # (a PNG of the current look) becomes a library image made from the model it was taken from.
        parent = unquote(self.headers.get("X-Parent", "")).strip()
        parents = []
        if parent:
            if db.get_asset(parent) is None:
                raise UserError("The parent asset for this upload doesn't exist.")
            parents = [parent]
        declared = int(self.headers.get("Content-Length", 0) or 0)
        if suffix not in {item for group in KINDS.values() for item in group}:
            self.drain(declared)   # never leave the file's bytes on a keep-alive socket
            self.close_connection = True
            raise UserError("Upload an image, video, audio, mesh, or text file.")
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise UserError("The request length isn't a number.")
        if length > MAX_UPLOAD:
            self.close_connection = True
            raise UserError(f"That file is larger than {MAX_UPLOAD // 2 ** 20} MB.")
        if length == 0:
            raise UserError("The upload was empty.")
        name = Path(unquote(self.headers.get("X-Filename", "upload"))).name
        asset_id = f"{jobs.new_id(Path(name).stem, '-u')}-u"
        if not SAFE_NAME.match(asset_id):
            raise UserError("That file name can't be used.")
        target = Path(config["assets_dir"]) / f"{asset_id}{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        left = length
        with open(target, "wb") as out:
            while left > 0:  # straight to disk in chunks: a 500 MB clip never fits in memory twice
                chunk = self.rfile.read(min(2 ** 20, left))
                if not chunk:
                    break
                out.write(chunk)
                left -= len(chunk)
        if left:
            target.unlink(missing_ok=True)
            raise UserError("The upload stopped partway.")
        tags = [tag.strip()[:40] for tag in unquote(self.headers.get("X-Tag", "")).split(",") if tag.strip()][:5]
        asset = db.insert_asset({"id": asset_id, "kind": kind_for(suffix), "path": str(target),
                                 "created": time.time(), "prompt": "", "params": {"source": name, "bytes": length},
                                 "parents": parents, "tags": tags, "meta": {}})
        if asset["kind"] == "video":
            posters_mod.make(config, asset)   # data/assets/<id>.poster.jpg, meta.poster; None if ffmpeg can't
        if asset["kind"] == "mesh":
            thumbs_mod.queue_make(config, asset)   # rendered picture of the uploaded model, in the background
        return asset

    def patch_asset(self, asset_id, body):
        """The user-editable fields only: tags, favorite, ingredient_name/type, project."""
        if db.get_asset(asset_id) is None:
            raise UserError("No such asset.")
        if not isinstance(body, dict):
            raise UserError("The patch isn't an object.")
        fields = {key: value for key, value in body.items() if key in ASSET_PATCH_FIELDS}
        if not fields:
            raise UserError("Nothing to change: tags, favorite, ingredient_name, ingredient_type, project.")
        if "tags" in fields and not isinstance(fields["tags"], list):
            raise UserError("tags must be a list.")
        if "favorite" in fields:
            fields["favorite"] = 1 if fields["favorite"] else 0
        if "ingredient_name" in fields:
            value = fields["ingredient_name"]
            fields["ingredient_name"] = None if value in (None, "") else ingredients.check_name(value)
            if fields["ingredient_name"]:
                ingredients.check_unique(fields["ingredient_name"], asset_id)
        if "ingredient_type" in fields:
            fields["ingredient_type"] = ingredients.check_type(fields["ingredient_type"])
            named = fields.get("ingredient_name") if "ingredient_name" in fields \
                else (db.get_asset(asset_id) or {}).get("ingredient_name")
            if fields["ingredient_type"] and not named:
                raise UserError("Set an ingredient_name before its type.")
        if "project" in fields and fields["project"] is not None:
            fields["project"] = str(fields["project"])[:120]
        return db.update_asset(asset_id, **fields)

    def checked_clips(self, clips):
        """The scenes' clips field: a list of {asset, trim_in, trim_out} pointing at video assets.
        An empty strip is allowed — "+ New scene" makes one, and the editor invites the first clip."""
        if not isinstance(clips, list):
            raise UserError("A scene's clips must be a list of {asset, trim_in, trim_out}.")
        checked = []
        for clip in clips:
            if not isinstance(clip, dict):
                raise UserError("Each clip is {asset, trim_in, trim_out}.")
            asset = db.get_asset(str(clip.get("asset") or ""))
            if asset is None or asset["kind"] != "video":
                raise UserError("Every scene clip must be a video asset in the library.")
            trim_in, trim_out = scenes_mod.trim_bounds(clip)
            checked.append({"asset": asset["id"], "trim_in": trim_in, "trim_out": trim_out})
        return checked

    def create_scene(self, body):
        """POST /api/scenes {name, project, clips}."""
        if not isinstance(body, dict):
            raise UserError("The scene isn't an object.")
        clips = self.checked_clips(body.get("clips"))
        scene_id = f"{jobs.new_id(str(body.get('name') or 'scene'), '-s')}-s"
        if not SAFE_NAME.match(scene_id):
            raise UserError("That scene name can't be used.")
        return db.insert_scene({"id": scene_id, "name": str(body.get("name") or "scene")[:120],
                                "project": str(body.get("project") or "")[:120] or None,
                                "created": time.time(), "clips": clips})

    def update_scene(self, scene_id, body):
        """POST /api/scenes/<id>: name, project, clips — whatever the strip editor sends."""
        if db.get_scene(scene_id) is None:
            raise UserError("No such scene.")
        if not isinstance(body, dict):
            raise UserError("The patch isn't an object.")
        fields = {}
        if "name" in body:
            fields["name"] = str(body.get("name") or "scene")[:120]
        if "project" in body:
            fields["project"] = str(body.get("project") or "")[:120] or None
        if "clips" in body:
            fields["clips"] = self.checked_clips(body.get("clips"))
        if not fields:
            raise UserError("Nothing to change: name, project, clips.")
        return db.update_scene(scene_id, **fields)

    def export_scene(self, scene_id):
        """Queue the scene's export as a job: module "scenes" (core), no GPU, no residency, parents = the clips."""
        scene = db.get_scene(scene_id)
        if scene is None:
            raise UserError("No such scene.")
        if len(scene.get("clips") or []) < 2:
            raise UserError("A scene export needs at least two clips.")
        clips = scene["clips"]
        return jobs.create(config, {"module": "scenes", "action": "export", "prompt": scene.get("name") or scene_id,
                                    "inputs": [clip["asset"] for clip in clips],
                                    "scene": scene_id, "clips": clips})


def prepare(cfg):
    """Dirs, schema, and the stale-job cleanup: nothing survives a restart (the queue lives in this process)."""
    for key in ("data_dir", "assets_dir", "jobs_dir"):
        Path(cfg[key]).mkdir(parents=True, exist_ok=True)
    db.init(cfg["db_path"])
    llm.configure(cfg)
    residency_mod.init(cfg, db)
    if residency_mod.get().managed(llm.MODEL_ID):   # [llm] vram_gb: the chat model shares the GPU under residency
        llm.before_call = lambda: residency_mod.get().ensure(llm.MODEL_ID, reason="job")
    jobs.recover()
    jobs.start(cfg)
    thumbs_mod.start(cfg)   # meshes registered before thumbnails existed get rendered, in the background
    posters_mod.start(cfg)  # videos registered before posters existed get them, on a background thread
    lineage_mod.start(cfg, lambda asset_id: delete_asset(asset_id, keep_row=True))   # old drafts to the trash


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(config_mod.REPO / "studio.toml"))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    global config
    config = config_mod.load(args.config)
    if args.port:
        config["port"] = args.port
    prepare(config)
    print(f"{config['name']}: serving on http://{args.host}:{config['port']}", flush=True)
    ThreadingHTTPServer((args.host, config["port"]), Handler).serve_forever()


if __name__ == "__main__":
    main()
