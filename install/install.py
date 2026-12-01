#!/usr/bin/env python3
"""Media Studio installer: ./install.sh [ENV] [--reuse] [--only wangp,hunyuan3d] [--name NAME] [--port 8091]

ENV is one of env/*.toml (5060ti, 5060, 7600m); without it the GPU is detected.
For every engine the env lists ([install] engines), the installer
  1. puts the upstream code in engines/<engine>/upstream at the commit pinned in engines/<engine>/source.toml
     and applies engines/<engine>/patches/*.patch,
  2. builds engines/<engine>/.venv from engines/<engine>/lock/<cuda|rocm>.txt (the exact packages of a box
     where it works), plus the engine's local builds (compiled extensions, editable installs),
  3. downloads the engine's models (WanGP downloads its own on first use).
--reuse links checkouts, venvs and models that already exist on this box (lianli / em680 layouts) instead of
downloading 100+ GB again. Then it writes studio.toml (if missing) and the systemd user services.
Re-running is safe: finished steps are skipped.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()
# Extra package indexes per backend: torch, and (cuda) ONNX Runtime's CUDA 13 builds (PyPI's onnxruntime-gpu is CUDA 12).
TORCH_INDEX = {"cuda": ["https://download.pytorch.org/whl/cu130",
                        "https://aiinfra.pkgs.visualstudio.com/PublicPackages/_packaging/onnxruntime-cuda-13/pypi/simple/"],
               # em680's torch 2.15.0+rocm7.14 came from AMD's TheRock builds; a fresh AMD box may need a newer pair
               # (torch + the GGUF HIP wheel rebuilt for it, engines/wangp/kernels-hip/BUILD.md). Untested.
               "rocm": ["https://stable.repo.amd.com/rocm/whl-next/",
                        "https://download.pytorch.org/whl/cpu"]}   # the CPU torch of the learned rig (lock/mia-rocm.txt)


def index_args(backend):
    """--extra-index-url for each of the backend's indexes."""
    return [arg for url in TORCH_INDEX[backend] for arg in ("--extra-index-url", url)]
# Packages that only exist as source and compile against torch (no build isolation, after the lock's torch is in).
BUILD_AGAINST_TORCH = {"torch-cluster", "torch-scatter", "torch-sparse"}
# Existing layouts --reuse looks for, first match wins: (what, candidates). Paths are relative to $HOME.
REUSE = {
    "wangp": {"upstream": ["Wan2GP"], ".venv": ["Wan2GP/.venv"]},
    "hunyuan3d": {"upstream": ["Hunyuan3D-2", "turnaround"], ".venv": ["Hunyuan3D-2/.venv", "turnaround/.venv"]},
    "ltx": {"upstream": ["LTX-2"], ".venv": ["LTX-2/.venv"]},
    "pixal3d": {"upstream": ["pixal3d-native/Pixal3D", "src/pixal3d/Pixal3D"], "trellis2": ["pixal3d-native/TRELLIS.2", "src/pixal3d/TRELLIS.2"],
                ".venv": ["pixal3d-native/.venv", "src/pixal3d/.venv"]},
    "characters": {"make-it-animatable": ["src/Make-It-Animatable"], ".venv-mia": ["src/mia-env"],
                   ".venv-blender": ["rig-blender/.venv"], "pytorch3d": ["src/pytorch3d"],
                   "mesh2motion": ["src/mesh2motion-app"], "node": ["opt/node"],
                   "mano": ["src/mano"], "mixamo": ["src/mixamo-clips"]},
}


def say(msg):
    print(f"[install] {msg}", flush=True)


def run(cmd, cwd=None, env=None, check=True):
    say("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env={**os.environ, **(env or {})}, check=check)


def toml(path):
    with open(path, "rb") as source:
        return tomllib.load(source)


def detect_env():
    """The env file for this machine's GPU, from nvidia-smi or the amdgpu driver."""
    if shutil.which("nvidia-smi"):
        name = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True).stdout
        if "5060 Ti" in name:
            return "5060ti"
        if "5060" in name:
            return "5060"
    for card in Path("/sys/class/drm").glob("card*/device"):
        try:
            if (card / "vendor").read_text().strip() == "0x1002" and int((card / "mem_info_vram_total").read_text()) > 6 * 2**30:
                return "7600m"
        except (OSError, ValueError):
            continue
    raise SystemExit("Couldn't tell which GPU this is. Name the env: ./install.sh 5060ti | 5060 | 7600m")


class Engine:
    def __init__(self, name, backend, env_name, reuse):
        self.name, self.backend, self.env, self.reuse = name, backend, env_name, reuse
        self.dir = REPO / "engines" / name
        self.source = toml(self.dir / "source.toml") if (self.dir / "source.toml").is_file() else {}

    def link_existing(self, what):
        """--reuse: point engines/<name>/<what> at this box's existing copy. True only for a reused (linked) copy:
        one the installer made itself is not reused, so its build steps still run (each has its own done-check)."""
        target = self.dir / what
        if target.is_symlink():
            return True
        if target.exists() or not self.reuse:
            return False
        for candidate in REUSE.get(self.name, {}).get(what, []):
            found = HOME / candidate
            if found.exists():
                target.symlink_to(found)
                say(f"{self.name}: {what} -> {found} (reused)")
                return True
        return False

    def checkout(self, what, spec):
        """A pinned git checkout at engines/<name>/<what>, with the spec's patches applied once."""
        dest = self.dir / what
        if self.link_existing(what):
            if (dest / ".git").exists():
                head = subprocess.run(["git", "-C", dest, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
                if not head.startswith(str(spec["commit"])[:7]):
                    say(f"note: {self.name}/{what} is at {head[:9]}, the pin is {str(spec['commit'])[:9]} (kept as it is)")
            return dest
        if (dest / ".git").exists():   # cloned, pinned and patched by an earlier run
            return dest
        run(["git", "clone", "--filter=blob:none", spec["repo"], dest])
        run(["git", "-C", dest, "checkout", "-q", spec["commit"]])
        for patch in spec.get("patches", []):
            run(["git", "-C", dest, "apply", self.dir / patch])
        return dest

    def venv(self, what=".venv", lock=None, python=None, extra=()):
        """engines/<name>/<what> built from a lock file, local entries (file://, -e) left to the caller."""
        dest = self.dir / what
        done = dest / ".media-studio-installed"   # written last: a venv cut off mid-install is rebuilt
        if self.link_existing(what) or done.exists():
            return dest
        if dest.exists():
            shutil.rmtree(dest)
        lock = lock or self.dir / "lock" / f"{self.backend}.txt"
        if not lock.is_file():
            raise SystemExit(f"{self.name}: no lock file {lock.relative_to(REPO)} for {self.backend}; this engine "
                             f"hasn't been set up on a {self.backend} box yet.")
        python = python or self.source.get("upstream", {}).get("python", "3.11")
        run(["uv", "venv", "--managed-python", "-p", python, dest])   # uv's own Python: has the headers extensions compile against
        pinned = dest / "requirements.lock"
        lines = [line for line in lock.read_text().splitlines()
                 if line.strip() and not line.startswith("-e") and "file://" not in line]
        late = [line for line in lines if line.split("==")[0].lower() in BUILD_AGAINST_TORCH]
        pinned.write_text("\n".join(line for line in lines if line not in late) + "\n")
        run(["uv", "pip", "install", "-p", dest / "bin" / "python", "-r", pinned, *index_args(self.backend),
             "--index-strategy", "unsafe-best-match", *extra])
        if late:   # source-only CUDA extensions: compiled against the torch just installed, GPU kernels included
            self.pip(dest, "setuptools", "wheel", "ninja")
            self.pip(dest, "--no-build-isolation", *late, env={"FORCE_CUDA": "1"} if self.backend == "cuda" else None)
        done.touch()
        return dest

    def pip(self, venv, *args, env=None):
        run(["uv", "pip", "install", "-p", venv / "bin" / "python", *args], env=env)


# ------------------------------------------------------------------ engines

def setup_wangp(e):
    up = e.checkout("upstream", e.source["upstream"])
    venv = e.venv()
    if e.backend == "rocm" and not e.link_existing(".venv"):
        e.pip(venv, "--no-deps", *sorted((e.dir / "kernels-hip").glob("*.whl")))
    say(f"wangp: models download on first use into {up}/ckpts (Animate 14B ~18 GB, LTX Q4 ~13 GB, ...)")


def setup_hunyuan3d(e):
    up = e.checkout("upstream", e.source["upstream"])
    venv = e.venv()
    if not e.reuse:
        e.pip(venv, "--no-deps", "-e", up)


def setup_ltx(e):
    up = e.checkout("upstream", e.source["upstream"])
    if not e.link_existing(".venv"):
        run(["uv", "sync", "--frozen", "--extra", "natten"], cwd=up, env={"UV_PROJECT_ENVIRONMENT": str(e.dir / ".venv")})
    models = up / "models" / "ltx-2.5"
    if not models.is_dir():
        say("ltx: downloading the LTX-2.5 distilled pack (~66 GB)")
        run([e.dir / ".venv" / "bin" / "hf", "download", "Lightricks/LTX-2.5",
             "diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors",
             "text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors",
             "vae/ltx-2.5-video-vae-conv-bf16.safetensors", "vae/ltx-2.5-audio-vae-bf16.safetensors",
             "model_patches/ltx-2.5-duration-head-bf16.safetensors",
             "latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors", "--local-dir", models])


def setup_pixal3d(e):
    spec = dict(e.source["upstream"])
    spec.update(spec.pop("by_env", {}).get(e.env, {}))
    e.checkout("upstream", spec)
    e.checkout("trellis2", e.source["trellis2"])
    venv = e.venv(python=spec.get("python"))
    if e.link_existing(".venv") or (venv / ".extensions-built").exists():
        return
    script = e.dir / ("build-extensions-rocm.sh" if e.backend == "rocm" else "build-extensions-cuda.sh")
    run(["bash", script], env={"ENGINE": str(e.dir), "PY": str(venv / "bin" / "python")})
    (venv / ".extensions-built").touch()
    say("pixal3d: weights (TencentARC/Pixal3D ~23 GB + DINOv3, MoGe-2, BiRefNet) download on first run")


def setup_characters(e):
    deps = e.source
    for what in ("make-it-animatable", "pytorch3d", "mesh2motion"):
        key = what.replace("-", "_")
        spec = deps[key]
        dest = e.checkout(what, spec)
        if what == "mesh2motion" and not (dest / "dist").is_dir():
            node_bin = node(e)
            patch = e.dir / "patches" / "mesh2motion-0001-local.patch"
            applied = subprocess.run(["git", "-C", dest, "apply", "--reverse", "--check", patch], capture_output=True).returncode == 0
            if not e.link_existing(what) and not applied:
                run(["git", "-C", dest, "apply", patch])
            run([node_bin / "npm", "ci"], cwd=dest, env={"PATH": f"{node_bin}:{os.environ['PATH']}"})
            run([node_bin / "npm", "run", "build"], cwd=dest, env={"PATH": f"{node_bin}:{os.environ['PATH']}"})
    e.venv(".venv-mia", lock=e.dir / "lock" / f"mia-{e.backend}.txt", python=deps["make_it_animatable"].get("python", "3.11"))
    e.venv(".venv-blender", lock=e.dir / "lock" / f"blender-{e.backend}.txt", python="3.11")
    mia = e.dir / "make-it-animatable"
    if not (mia / "output" / "best" / "new" / "bw.pth").exists():   # the learned rig's checkpoints (1.3 GB), per its README
        say("characters: downloading Make-It-Animatable's pretrained models (1.3 GB)")
        run([e.dir / ".venv-mia" / "bin" / "hf", "download", "jasongzy/Make-It-Animatable",
             "--include", "output/best/new/**", "--local-dir", mia])
    node_bin = node(e)
    if not (e.dir / "rig-runner" / "node_modules").is_dir():
        run([node_bin / "npm", "ci"], cwd=e.dir / "rig-runner", env={"PATH": f"{node_bin}:{os.environ['PATH']}"})
    for what, how in (("mano", "register at https://mano.is.tue.mpg.de (non-commercial) and unpack the models here"),
                      ("mixamo", "copy the private clip library here")):
        if not e.link_existing(what) and not (e.dir / what).exists():
            say(f"characters: engines/characters/{what} is missing: {how}. Hands / Mixamo clips stay off until then.")


def node(e):
    """Node 24 for the rig runner and the Mesh2Motion build: this box's, or a copy fetched into engines/characters/node."""
    if e.link_existing("node"):
        return e.dir / "node" / "bin"
    dest = e.dir / "node"
    if not (dest / "bin" / "node").exists():
        version = "v24.22.2"
        tar = e.dir / f"node-{version}.tar.xz"
        run(["curl", "-fsSL", "-o", tar, f"https://nodejs.org/dist/{version}/node-{version}-linux-x64.tar.xz"])
        dest.mkdir()
        run(["tar", "xJf", tar, "-C", dest, "--strip-components=1"])
        tar.unlink()
    return dest / "bin"


# ------------------------------------------------------------------ the box

def write_studio_toml(env_name, name, port):
    path = REPO / "studio.toml"
    if path.is_file():
        say("studio.toml exists; left as it is")
        return
    path.write_text(f'''# This box's own settings (not in git). GPU settings come from env/{env_name}.toml; override any key here.
env = "{env_name}"
name = "{name}"
port = {port}
data_dir = "data"

# The language model the modules use (music lyrics, prompt enhancing, Chat): an OpenAI-style server.
[llm]
url = "http://192.168.86.70:8900/v1/chat/completions"
model = "Qwen3.8 Flash Next"

[services.turnaround]          # the characters app (engines/characters), started by media-studio-characters.service
url = "http://127.0.0.1:{port + 1}"
mixamo_dir = "{REPO / 'engines' / 'characters' / 'mixamo'}"

# [process_env]                # box-specific engine environment, e.g. on em680:
# ROCR_VISIBLE_DEVICES = "1"
''')
    say(f"wrote studio.toml (env {env_name}, port {port}; characters app on {port + 1})")


def write_services(port):
    units = HOME / ".config" / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    (units / "media-studio.service").write_text(f"""[Unit]
Description=Media Studio ({REPO})
After=network-online.target

[Service]
WorkingDirectory={REPO / 'app'}
ExecStart=/usr/bin/python3 -m studio.server --config {REPO / 'studio.toml'}
Restart=on-failure

[Install]
WantedBy=default.target
""")
    (units / "media-studio-characters.service").write_text(f"""[Unit]
Description=Media Studio characters app
After=network-online.target

[Service]
ExecStart={REPO / 'engines' / 'characters' / 'start.sh'} {port + 1}
Restart=on-failure

[Install]
WantedBy=default.target
""")
    run(["systemctl", "--user", "daemon-reload"], check=False)
    say("services written: systemctl --user enable --now media-studio media-studio-characters")


def cuda_toolkit(major="13"):
    """Point CUDA_HOME/PATH at a CUDA <major>.x toolkit for every extension build. torch is built for CUDA 13; a box
    can have Ubuntu's CUDA 12 nvcc first on PATH (jonsbo: /usr/bin/nvcc) next to NVIDIA's /usr/local/cuda-13.x."""
    def release(nvcc):
        out = subprocess.run([str(nvcc), "--version"], capture_output=True, text=True).stdout
        return out.split("release ")[1].split(",")[0] if "release " in out else ""
    if os.environ.get("CUDA_HOME"):
        return
    found = shutil.which("nvcc")
    candidates = sorted(Path("/usr/local").glob(f"cuda-{major}.*"), key=lambda d: [int(x) for x in d.name[5:].split(".") if x.isdigit()],
                        reverse=True) + ([Path(found).resolve().parent.parent] if found else [])
    for home in candidates:
        if (home / "bin" / "nvcc").exists() and release(home / "bin" / "nvcc").startswith(f"{major}."):
            os.environ["CUDA_HOME"] = str(home)
            os.environ["PATH"] = f"{home / 'bin'}:{os.environ['PATH']}"
            say(f"CUDA toolkit: {home}")
            return
    say(f"note: no CUDA {major}.x toolkit (nvcc) found; compiled extensions (Pixal3D, torch-cluster) will fail. "
        f"Install cuda-toolkit-{major}-x from NVIDIA's apt repo.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("env", nargs="?", help="5060ti | 5060 | 7600m (default: detect the GPU)")
    ap.add_argument("--reuse", action="store_true", help="link this box's existing checkouts, venvs and models")
    ap.add_argument("--only", default="", help="comma-separated engines to set up (default: the env's list)")
    ap.add_argument("--name", default=os.uname().nodename)
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--no-services", action="store_true")
    a = ap.parse_args()
    env_name = a.env or detect_env()
    env_file = REPO / "env" / f"{env_name}.toml"
    if not env_file.is_file():
        raise SystemExit(f"No env/{env_name}.toml. Pick one of: {', '.join(p.stem for p in (REPO / 'env').glob('*.toml'))}")
    install = toml(env_file).get("install", {})
    backend = install.get("backend", "cuda")
    engines = [x for x in (a.only.split(",") if a.only else install.get("engines", [])) if x]
    missing = [tool for tool in ("git", "uv", "ffmpeg", "curl") if not shutil.which(tool)]
    if missing:
        raise SystemExit(f"Install these first: {' '.join(missing)} (uv: curl -LsSf https://astral.sh/uv/install.sh | sh)")
    if "libOpenGL.so.0" not in subprocess.run(["ldconfig", "-p"], capture_output=True, text=True).stdout:
        say("note: libOpenGL.so.0 is missing (sudo apt install libopengl0): pymeshlab can't load meshes without it, "
            "so character shapes fail at the solidify step")
    if sys.version_info < (3, 11):
        raise SystemExit("The studio needs python3 >= 3.11 (tomllib).")
    if backend == "cuda":
        cuda_toolkit()
    say(f"env {env_name} ({backend}); engines: {', '.join(engines)}{' (reusing what this box has)' if a.reuse else ''}")
    for name in engines:
        say(f"--- {name}")
        globals()[f"setup_{name}"](Engine(name, backend, env_name, a.reuse))
    write_studio_toml(env_name, a.name, a.port)
    if not a.no_services:
        write_services(a.port)
    say("done. Start: systemctl --user enable --now media-studio media-studio-characters")


if __name__ == "__main__":
    main()
