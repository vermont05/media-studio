"""The studio's config: built-in defaults <- env/<gpu>.toml <- the box's own studio.toml.

env/<gpu>.toml (in the repo) holds what depends on the GPU: memory profile, VRAM floor, resolutions and steps per
module, extra environment for the engine processes (ROCm settings), which modules this GPU runs.
studio.toml (on the box, not in git) holds what depends on the box: name, port, data_dir, llm, peers, services,
and `env = "5060ti" | "5060" | "7600m"`. Any key may be overridden there.

Engines live in engines/<name>/ (venv in .venv, upstream checkout in upstream/, our scripts in workers/), so
runtimes don't have to be listed: each engine that is installed becomes runtimes.<name> automatically.
Relative paths are resolved against the repo root, so the server can be started from anywhere.
"""
import socket
import sys
import tomllib
from pathlib import Path

APP = Path(__file__).resolve().parent.parent      # app/
REPO = APP.parent                                  # the repo root
ROOT = APP                                         # kept for callers that resolve app files (web/, modules/)
ENGINES = ("wangp", "hunyuan3d", "ltx", "pixal3d", "characters")

DEFAULTS = {
    "name": socket.gethostname(),
    "port": 8091,
    "data_dir": "data",
    "env": "",
    "modules": [],
    "runtimes": {},
    "peers": [],
    "services": {},             # [services.<name>] url = ... : an app this box talks to (the characters app)
    "min_free_vram_mib": 8000,  # a one-shot job (LTX, swap, 3D) refuses to start below this free VRAM
    "idle_unload_seconds": 600,  # a model idle in VRAM this long is unloaded to RAM; 0 = never
    "library": {"draft_days": 14},   # a draft this many days old is moved to the trash; 0 = keep them
    "process_env": {},          # extra environment for every engine process (ROCm settings on AMD)
}


def _resolved(value, base=REPO):
    """A path string made absolute against the repo root, keeping ~ expansion."""
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else base / path)


def _merge(base, extra):
    """Tables merge key by key (env/x.toml [swap] + studio.toml [swap]); everything else is replaced."""
    out = dict(base)
    for key, value in extra.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _read(path):
    with open(path, "rb") as source:
        return tomllib.load(source)


def engine_paths(name):
    """Where an engine's pieces are: its folder, venv python, upstream checkout and our workers."""
    folder = REPO / "engines" / name
    return {"dir": str(folder), "python": str(folder / ".venv" / "bin" / "python"),
            "repo": str(folder / "upstream"), "workers": str(folder / "workers")}


def load(path=None):
    """studio.toml (default: the repo root's) over its env file over DEFAULTS; a missing file is plain defaults."""
    path = Path(path) if path else REPO / "studio.toml"
    local = _read(path) if path.is_file() else {}
    config = dict(DEFAULTS)
    env_name = str(local.get("env") or "")
    if env_name:
        env_file = REPO / "env" / f"{env_name}.toml"
        if not env_file.is_file():
            raise SystemExit(f"studio.toml says env = {env_name!r}, but {env_file} doesn't exist.")
        config = _merge(config, _read(env_file))
    config = _merge(config, local)
    config["env"] = env_name
    config["config_path"] = str(path.resolve())
    config["root"] = str(APP)
    config["repo"] = str(REPO)
    # A box may keep its modules elsewhere (tests run a copy of modules/ with fake runtimes in it).
    config["modules_dir"] = _resolved(config.get("modules_dir") or APP / "modules")
    config["web_dir"] = str(APP / "web")
    config["data_dir"] = _resolved(config["data_dir"])
    config["assets_dir"] = str(Path(config["data_dir"]) / "assets")
    config["jobs_dir"] = str(Path(config["data_dir"]) / "jobs")
    config["db_path"] = str(Path(config["data_dir"]) / "studio.db")

    engines = {name: engine_paths(name) for name in ENGINES}
    runtimes = {}
    for name, paths in engines.items():   # every installed engine is a runtime without being listed
        if Path(paths["python"]).exists():
            runtimes[name] = {"python": paths["python"], "repo": paths["repo"], "workers": paths["workers"]}
    runtimes.setdefault("wangp", {}).setdefault("runner", str(Path(engines["wangp"]["workers"]) / "wangp_runner.py"))
    for name, value in (config.get("runtimes") or {}).items():   # explicit entries (tests, odd boxes) win
        value = dict(value) if isinstance(value, dict) else {"python": value}
        value = {key: _resolved(item) if key in ("python", "repo", "runner", "workers") else item for key, item in value.items()}
        runtimes[name] = {**runtimes.get(name, {}), **value}
    llm = config.get("llm") or {}
    if llm.get("vram_gb") and "llm" not in runtimes:   # [llm] vram_gb = the studio loads/unloads the chat model itself
        url = str(llm.get("url") or "")
        base = url.split("/v1/")[0] if "/v1/" in url else url.rstrip("/")
        runtimes["llm"] = {"python": sys.executable, "runner": str(APP / "runtimes" / "llm_runner.py"),
                           "env": {"LLM_BASE": base, "LLM_MODEL": str(llm.get("model") or "")}}
    if config.get("workers_dir"):   # one folder standing in for every engine's workers/ (the e2e tests' fake workers)
        workers = _resolved(config["workers_dir"])
        for name in ENGINES:
            engines[name]["workers"] = workers
            if name in runtimes:
                runtimes[name]["workers"] = workers
    config["runtimes"] = runtimes
    config["engines"] = engines
    config["modules"] = list(config.get("modules") or [])
    config["peers"] = list(config.get("peers") or [])
    services = {}
    for name, value in (config.get("services") or {}).items():
        entry = dict(value) if isinstance(value, dict) else {"url": value}
        entry["url"] = str(entry.get("url") or "").rstrip("/")
        services[name] = entry
    config["services"] = services
    config["min_free_vram_mib"] = int(config.get("min_free_vram_mib") or DEFAULTS["min_free_vram_mib"])
    config["process_env"] = {str(key): str(value) for key, value in (config.get("process_env") or {}).items()}
    return config


def section(config, name):
    """A module's tuning table from the env file (e.g. config["swap"]), {} when the env sets none."""
    value = config.get(name)
    return dict(value) if isinstance(value, dict) else {}
