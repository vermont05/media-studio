"""The library in sqlite: one connection per thread, WAL so the worker and requests don't block each other.

json columns (params, parents, tags, outputs, meta) are stored as text and decoded on read.
"""
import json
import sqlite3
import threading
import time

_schema = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS assets (
  id TEXT PRIMARY KEY, kind TEXT, path TEXT, project TEXT, created REAL, prompt TEXT,
  params TEXT, parents TEXT, tags TEXT, ingredient_name TEXT NULL, ingredient_type TEXT NULL,
  favorite INTEGER DEFAULT 0, job TEXT NULL, meta TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, module TEXT, action TEXT, status TEXT, stage TEXT, progress REAL,
  params TEXT, outputs TEXT, error TEXT, created REAL, started REAL, finished REAL, meta TEXT,
  steps TEXT
);
CREATE TABLE IF NOT EXISTS scenes (
  id TEXT PRIMARY KEY, name TEXT, project TEXT, created REAL, clips TEXT
);
CREATE TABLE IF NOT EXISTS timings (
  id INTEGER PRIMARY KEY, box TEXT, model TEXT, runtime TEXT, from_state TEXT, to_state TEXT,
  seconds REAL, vram_mib INTEGER, ram_mib INTEGER, ts REAL
);
"""

JSON_COLUMNS = {"params", "parents", "tags", "outputs", "meta", "clips", "steps"}
_thread = threading.local()
_db_path = None


ASSET_MIGRATIONS = (("ingredient_name", "TEXT NULL"), ("ingredient_type", "TEXT NULL"), ("meta", "TEXT"))


def init(path):
    """Point the helpers at a db file, make sure the schema exists, and add columns a table predates
    (CREATE TABLE IF NOT EXISTS never touches an existing table, so old dbs migrate with ALTER TABLE)."""
    global _db_path
    _db_path = str(path)
    connection = conn()
    connection.executescript(_schema)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(assets)")}
    for column, ddl in ASSET_MIGRATIONS:
        if column not in columns:
            connection.execute(f"ALTER TABLE assets ADD COLUMN {column} {ddl}")
    columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
    if "meta" not in columns:
        connection.execute("ALTER TABLE jobs ADD COLUMN meta TEXT")
    if "steps" not in columns:
        connection.execute("ALTER TABLE jobs ADD COLUMN steps TEXT")
    connection.commit()
    return connection


def conn():
    """This thread's connection: sqlite connections are not shareable across threads."""
    existing = getattr(_thread, "conn", None)
    if existing is None:
        if _db_path is None:
            raise RuntimeError("db.init() must run before any query")
        existing = sqlite3.connect(_db_path, timeout=30)
        existing.row_factory = sqlite3.Row
        existing.execute("PRAGMA journal_mode=WAL")
        _thread.conn = existing
    return existing


def close():
    """Close this thread's connection, if it has one. Request threads call this when they finish:
    ThreadingHTTPServer starts a thread per request, and unclosed connections leak two fds each."""
    existing = getattr(_thread, "conn", None)
    if existing is not None:
        _thread.conn = None
        try:
            existing.close()
        except sqlite3.Error:
            pass


def _encode(row):
    """json columns become text before they go to sqlite."""
    return {key: (json.dumps(value) if key in JSON_COLUMNS and value is not None and not isinstance(value, str) else value)
            for key, value in row.items()}


def _decode(row):
    """json columns come back as real lists/dicts; a broken value decodes to empty, never a crash."""
    if row is None:
        return None
    item = dict(row)
    for key in JSON_COLUMNS:
        if key in item:
            is_list = key in ("parents", "tags", "outputs", "steps")
            try:
                item[key] = json.loads(item[key]) if item[key] else ([] if is_list else {})
            except (ValueError, TypeError):
                item[key] = [] if is_list else {}
    return item


JOB_FIELDS = ("module", "action", "status", "stage", "progress", "params", "outputs", "error",
              "created", "started", "finished", "meta", "steps")


def insert_job(job):
    """Add a queued job row; unknown keys are dropped so a module can't invent columns."""
    columns = ("id", *JOB_FIELDS)
    row = _encode({key: job.get(key) for key in columns})
    conn().execute(f"INSERT INTO jobs ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                   [row[key] for key in columns])
    conn().commit()
    return get_job(job["id"])


def update_job(job_id, **fields):
    """Touch only the given fields (status, stage, progress, ...); used by the worker with a throttle."""
    fields = _encode({key: value for key, value in fields.items() if key in JOB_FIELDS})
    if fields:
        conn().execute(f"UPDATE jobs SET {', '.join(f'{key} = ?' for key in fields)} WHERE id = ?",
                       [*fields.values(), job_id])
        conn().commit()
    return get_job(job_id)


def get_job(job_id):
    """One job as a dict with json columns decoded, or None."""
    return _decode(conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone())


def list_jobs(module=None, limit=50):
    """Newest jobs first, optionally one module's only."""
    sql, args = "SELECT * FROM jobs", []
    if module:
        sql += " WHERE module = ?"
        args.append(module)
    sql += " ORDER BY created DESC LIMIT ?"
    args.append(max(1, int(limit)))
    return [_decode(row) for row in conn().execute(sql, args)]


ASSET_FIELDS = ("kind", "path", "project", "created", "prompt", "params", "parents", "tags",
                "ingredient_name", "ingredient_type", "favorite", "job", "meta")


def insert_asset(asset):
    """Add an asset row; id is required, anything not in the schema is dropped.
    The lineage hook then gives it its creation (meta.group) and its draft flags — see studio/lineage.py."""
    row = {"id": asset["id"], **{key: asset.get(key) for key in ASSET_FIELDS}}
    for key in ("parents", "tags"):
        row[key] = row[key] if isinstance(row[key], list) else []
    encoded = _encode(row)
    keys = ["id", *ASSET_FIELDS]
    conn().execute(f"INSERT INTO assets ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                   [encoded[key] for key in keys])
    conn().commit()
    from . import lineage   # function-level on purpose: lineage reads the library through this module
    return lineage.on_insert(get_asset(asset["id"]))


def update_asset(asset_id, **fields):
    """Tags, favorite, ingredient_name/type, project: the fields the user edits on an asset."""
    fields = {key: value for key, value in fields.items() if key in ASSET_FIELDS}
    if fields:
        encoded = _encode(fields)
        conn().execute(f"UPDATE assets SET {', '.join(f'{key} = ?' for key in fields)} WHERE id = ?",
                       [*[encoded[key] for key in fields], asset_id])
        conn().commit()
    return get_asset(asset_id)


def get_asset(asset_id):
    """One asset as a dict with json columns decoded, or None."""
    return _decode(conn().execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone())


def list_assets(kind=None, project=None, q=None, limit=60, before=None, parent=None, favorite=None,
                dismissed=None, ingredients=None, drafts=None):
    """The library grid: newest first; before is a created-cursor for paging; q searches prompt/tags/name;
    parent lists a made-from asset's children; favorite=1 keeps favorites only; dismissed=1 also lists the
    variants a module panel dismissed (tags "dismissed") — by default they stay hidden;
    drafts=1 also lists a creation's drafts (meta.draft: the redraws, the mesh a rig replaced) — by default
    they stay hidden the same way; ingredients=1 keeps only the named ingredients."""
    sql, args = "SELECT * FROM assets WHERE 1=1", []
    if not dismissed:
        sql += ' AND tags NOT LIKE ?'
        args.append('%"dismissed"%')
    if not drafts:
        sql += ' AND meta NOT LIKE ?'
        args.append('%"draft": true%')
    if ingredients:
        sql += " AND ingredient_name IS NOT NULL"
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    if project:
        sql += " AND project = ?"
        args.append(project)
    if parent:
        sql += ' AND parents LIKE ?'  # parents is stored as json text: "id" with quotes, so no prefix matches
        args.append(f'%"{parent}"%')
    if favorite:
        sql += " AND favorite = 1"
    if before is not None:
        sql += " AND created < ?"
        args.append(float(before))
    if q:
        sql += " AND (prompt LIKE ? OR tags LIKE ? OR ingredient_name LIKE ? OR id LIKE ? OR params LIKE ?)"
        args.extend([f"%{q}%"] * 5)  # params LIKE catches the uploaded file name
    sql += " ORDER BY created DESC LIMIT ?"
    args.append(max(1, int(limit)))
    return [_decode(row) for row in conn().execute(sql, args)]


def insert_timing(row):
    """One model transition we timed: box, model, runtime, from/to state, seconds, the runner's MiB numbers."""
    columns = ("box", "model", "runtime", "from_state", "to_state", "seconds", "vram_mib", "ram_mib", "ts")
    values = [row.get(key) for key in columns]
    conn().execute(f"INSERT INTO timings ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", values)
    conn().commit()
    return values


def list_timings(limit=2000):
    """The timing rows oldest first, so stats() can take medians over the whole history."""
    rows = conn().execute("SELECT * FROM timings ORDER BY ts ASC LIMIT ?", (max(1, int(limit)),)).fetchall()
    return [dict(row) for row in rows]


def insert_timing(box=None, model=None, runtime=None, from_state=None, to_state=None,
                  seconds=None, vram_mib=None, ram_mib=None, ts=None):
    """One timed model transition: disk->vram and ram->vram are different rows, and that is the point."""
    row = {"box": box, "model": model, "runtime": runtime, "from_state": from_state,
           "to_state": to_state, "seconds": seconds, "vram_mib": vram_mib, "ram_mib": ram_mib,
           "ts": ts if ts is not None else time.time()}
    conn().execute("INSERT INTO timings (box, model, runtime, from_state, to_state, seconds, vram_mib, ram_mib, ts) "
                   "VALUES (:box, :model, :runtime, :from_state, :to_state, :seconds, :vram_mib, :ram_mib, :ts)", row)
    conn().commit()


def list_timings(limit=2000):
    """The timings table newest first (the Models panel reads counts, medians and p90s from it)."""
    rows = conn().execute("SELECT * FROM timings ORDER BY ts DESC LIMIT ?", (int(limit),)).fetchall()
    return [dict(row) for row in rows]


def fail_running_jobs(reason):
    """At startup the queue is gone, so any job left running can only be reported as failed.
    A job waiting for a review died with the old process too: nothing can resume it."""
    conn().execute("UPDATE jobs SET status = 'failed', stage = NULL, error = ?, finished = ? WHERE status IN ('running', 'queued', 'waiting', 'reviewed')",
                   (reason, None))
    conn().commit()


SCENE_FIELDS = ("name", "project", "created", "clips")


def insert_scene(scene):
    """Add a scene row; id is required, anything not in the schema is dropped (clips is json)."""
    row = {"id": scene["id"], **{key: scene.get(key) for key in SCENE_FIELDS}}
    row["clips"] = row["clips"] if isinstance(row["clips"], list) else []
    encoded = _encode(row)
    keys = ["id", *SCENE_FIELDS]
    conn().execute(f"INSERT INTO scenes ({', '.join(keys)}) VALUES ({', '.join('?' * len(keys))})",
                   [encoded[key] for key in keys])
    conn().commit()
    return get_scene(scene["id"])


def update_scene(scene_id, **fields):
    """The fields a scene edit touches (name, project, clips); unknown keys are dropped."""
    fields = _encode({key: value for key, value in fields.items() if key in SCENE_FIELDS})
    if fields:
        conn().execute(f"UPDATE scenes SET {', '.join(f'{key} = ?' for key in fields)} WHERE id = ?",
                       [*[fields[key] for key in fields], scene_id])
        conn().commit()
    return get_scene(scene_id)


def get_scene(scene_id):
    """One scene as a dict with clips decoded, or None."""
    return _decode(conn().execute("SELECT * FROM scenes WHERE id = ?", (scene_id,)).fetchone())


def list_scenes(project=None, limit=100):
    """Newest scenes first, optionally one project's only."""
    sql, args = "SELECT * FROM scenes", []
    if project:
        sql += " WHERE project = ?"
        args.append(project)
    sql += " ORDER BY created DESC LIMIT ?"
    args.append(max(1, int(limit)))
    return [_decode(row) for row in conn().execute(sql, args)]


def delete_asset(asset_id):
    """Remove one asset's row (its files are the caller's: see server.delete_asset)."""
    conn().execute("DELETE FROM assets WHERE id = ?", (asset_id,))
    conn().commit()


def delete_scene(scene_id):
    """Remove a scene (its clips' assets stay in the library)."""
    conn().execute("DELETE FROM scenes WHERE id = ?", (scene_id,))
    conn().commit()
