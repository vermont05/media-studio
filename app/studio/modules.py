"""The module registry: scan modules/*/module.json, say what this box can run, and load each runnable api.py.

A module's api.py must expose create(action, body, ctx) -> params (validate, raise UserError)
and run(job, ctx) -> list of output asset dicts; run() is called on the single worker thread.
Loading is lazy and remembered, so an import that explodes marks the module unrunnable, not the server.
"""
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from . import db, probe as probe_mod
from .errors import UserError

SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_loaded = {}      # module id -> api module


def resolve_path(need, config):
    """A manifest's needs.paths entry with the engines filled in: ${ltx} is the ltx engine's upstream checkout,
    ${workers} is engines/wangp/workers. An engine that isn't installed resolves to "", so the module reports
    that path as missing (and isn't offered on this box)."""
    text = str(need)
    for name, spec in (config.get("runtimes") or {}).items():
        text = text.replace("${" + name + "}", str((spec or {}).get("repo") or ""))
    workers = ((config.get("engines") or {}).get("wangp") or {}).get("workers") or ""
    if "${video}" in text:   # the env's video engine: LTX's models folder, or WanGP's video worker
        runtimes = config.get("runtimes") or {}
        engine = (config.get("video") or {}).get("engine", "ltx") if isinstance(config.get("video"), dict) else "ltx"
        if engine == "wangp":
            found = str(Path(str((runtimes.get("wangp") or {}).get("workers") or "")) / "video_worker.py") if runtimes.get("wangp", {}).get("python") else ""
        else:
            found = str(Path(str((runtimes.get("ltx") or {}).get("repo") or "")) / "models" / "ltx-2.5") if runtimes.get("ltx", {}).get("repo") else ""
        text = text.replace("${video}", found)
    return text.replace("${workers}", str(workers))


def scan(modules_dir):
    """Every module folder with a readable manifest, sorted by order (missing order sorts last)."""
    found = []
    base = Path(modules_dir)
    if not base.is_dir():
        return found
    for folder in sorted(base.iterdir()):
        manifest = folder / "module.json"
        if not (folder / "api.py").is_file() or not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        data.setdefault("id", folder.name)
        data["_dir"] = str(folder)
        found.append(data)
    return sorted(found, key=lambda m: (m.get("order", 999), m.get("id", "")))


def runnable(manifest, probe_data, config):
    """(bool, reason): the probe's verdict against the manifest's needs (backends, vram, paths,
    services from box.toml's [services]), plus box.toml's module list."""
    module_id = manifest.get("id", "")
    if not SAFE_ID.match(module_id):
        return False, "The module id isn't a plain name."
    if not manifest.get("actions"):
        return False, "The manifest lists no actions."
    enabled = config.get("modules") or []
    if enabled and module_id not in enabled:
        return False, "Not enabled in box.toml."
    needs = manifest.get("needs") or {}
    backends = needs.get("backends") or ["cpu"]
    if probe_data["backend"] not in backends:
        return False, f"Runs on {'/'.join(backends)}; this box is '{probe_data['backend']}'."
    min_vram = float(needs.get("min_vram_gb") or 0)
    if min_vram and probe_data["vram_total_mib"] / 1024 < min_vram:
        return False, f"Needs {min_vram:g} GB of VRAM; this box has {probe_data['vram_total_mib'] / 1024:.1f} GB."
    missing = []
    for need in needs.get("paths") or []:
        path = Path(resolve_path(need, config)).expanduser()
        if not path.exists():
            missing.append(str(path) if str(path) else f"{need} (box.toml has no [runtimes] entry for it)")
    if missing:
        return False, f"Missing path: {', '.join(missing)}"
    for name in needs.get("services") or []:
        entry = (config.get("services") or {}).get(str(name)) or {}
        url = str(entry.get("url") or "")
        if not url:
            return False, f"Needs the '{name}' service: box.toml has no [services.{name}] url."
        if not probe_mod.service_ok(url):
            return False, f"Service '{name}' isn't answering at {url}."
    if not (Path(manifest["_dir"]) / "api.py").is_file():
        return False, "No api.py in the module folder."
    return True, ""


def load_api(manifest):
    """Import a runnable module's api.py by path (a plain module, not a package import)."""
    module_id = manifest["id"]
    if module_id in _loaded:
        return _loaded[module_id]
    path = Path(manifest["_dir"]) / "api.py"
    spec = importlib.util.spec_from_file_location(f"studio_module_{module_id}", path)
    api = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = api
    try:
        spec.loader.exec_module(api)
    except Exception as error:
        sys.modules.pop(spec.name, None)
        raise UserError(f"Module '{module_id}' failed to load: {type(error).__name__}: {error}")
    if not (hasattr(api, "create") and hasattr(api, "run")):
        raise UserError(f"Module '{module_id}' must expose create(action, body, ctx) and run(job, ctx).")
    _loaded[module_id] = api
    return api


def catalog(config):
    """All modules with this box's verdict, newest probe included; cached for the request threads."""
    data = probe_mod.probe(config["data_dir"])
    out = []
    for manifest in scan(config["modules_dir"]):
        ok, reason = runnable(manifest, data, config)
        out.append({
            "id": manifest["id"], "title": manifest.get("title", manifest["id"]),
            "icon": manifest.get("icon", ""), "order": manifest.get("order", 999), "ui": manifest.get("ui", ""),
            "runnable": ok, "reason": reason, "core": bool(manifest.get("core")),
            "nav": manifest.get("nav", True),   # the page's tab for this module: false = no tab, {tab, tabTitle, tabIcon} = a shared tab
            "actions": manifest.get("actions", []), "models": manifest.get("models", []),
            "needs": manifest.get("needs", {}), "steps": manifest.get("steps", {}),
        })
    return data, out


def manifest_for(module_id, config):
    """A module's manifest dict, or None if the folder isn't there."""
    for manifest in scan(config["modules_dir"]):
        if manifest["id"] == module_id:
            return manifest
    return None


def make_ctx(config, job, job_dir, log, progress, step=None):
    """The module's view of the box: config, db helpers, its job dir, logging, progress. residency is T2's.
    step(name, detail, fraction) walks the job's manifest steps (T8a); progress() reports the running one."""
    return SimpleNamespace(config=config, db=db, job=job, job_dir=str(job_dir),
                           log=log, progress=progress, step=step, residency=None)
