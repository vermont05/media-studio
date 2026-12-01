"""What this box can run: GPU backend and VRAM, RAM, free disk. Cached so requests don't shell out per hit.

Every GPU query is best-effort: a missing tool, a bad reply, or an odd format falls back to cpu
rather than crashing a request. free_vram_mib() refreshes only the free number, cheaply, per call.
service_ok() asks a borrowed app (box.toml's [services]) whether it answers, cached so /api/box stays fast.
"""
import json
import shutil
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

TTL = 30.0
SERVICE_TTL = 15.0   # a service probe is a network call: remember the answer for a bit
_lock = threading.Lock()
_cache = {"ts": 0.0, "data": None}
_services = {}       # url -> (checked at, answering)


def _nvidia():
    """(name, total_mib, used_mib) from nvidia-smi, or None. nounits keeps the numbers plain."""
    if not shutil.which("nvidia-smi"):
        return None
    out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used",
                          "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
    # Take the biggest card: a box with an iGPU plus a real GPU should report the real one.
    rows = [line.split(",") for line in out.strip().splitlines() if "," in line]
    best = max(rows, key=lambda row: int(row[1].strip()))
    return best[0].strip(), int(best[1]), int(best[2])


def _rocm():
    """(name, total_mib, used_mib) from rocm-smi (amd-smi as backup), or None."""
    if shutil.which("rocm-smi"):
        out = subprocess.run(["rocm-smi", "--showmeminfo", "vram", "--json"],
                             capture_output=True, text=True, timeout=10).stdout
        cards = json.loads(out)
        for card, info in sorted(cards.items()):
            total = int(float(info.get("Total Memory (B)", 0)))
            used = int(float(info.get("Used Memory (B)", info.get("Total Used Memory (B)", 0))))
            if total:
                return card, total // 2**20, used // 2**20
    if shutil.which("amd-smi"):  # amd-smi on newer stacks: per-card vram levels in bytes
        out = subprocess.run(["amd-smi", "static", "--json", "--merge"], capture_output=True, text=True, timeout=10).stdout
        for card in json.loads(out).get("static", []):
            for level in card.get("vram", []) or []:
                total, used = int(level.get("total", 0)), int(level.get("used", 0))
                if total:
                    return card.get("device", "amdgpu"), total // 2**20, used // 2**20
    return _amdgpu_sysfs()


def _amdgpu_sysfs():
    """(name, total_mib, used_mib) from the amdgpu driver's own counters, or None. A ROCm that came as pip packages
    (TheRock, as on em680) installs neither rocm-smi nor amd-smi; the kernel driver is always there. The biggest
    card wins, so an iGPU next to a discrete GPU (em680: 680M + 7600M XT) reports the real one."""
    best = None
    for device in Path("/sys/class/drm").glob("card*/device"):
        try:
            if (device / "vendor").read_text().strip() != "0x1002":
                continue
            total = int((device / "mem_info_vram_total").read_text())
            used = int((device / "mem_info_vram_used").read_text())
        except (OSError, ValueError):
            continue
        if best is None or total > best[1]:
            name = f"amdgpu {(device / 'device').read_text().strip()}" if (device / "device").exists() else "amdgpu"
            best = (name, total, used)
    if best is None or best[1] < 2 * 2**30:   # a 512 MB iGPU carve-out alone is not a GPU to run models on
        return None
    return best[0], best[1] // 2**20, best[2] // 2**20


def _gpu():
    """The backend line: cuda if nvidia-smi answers, rocm if the AMD tools do, else cpu."""
    try:
        found = _nvidia()
        if found:
            return ("cuda",) + found
    except Exception:
        pass
    try:
        found = _rocm()
        if found:
            return ("rocm",) + found
    except Exception:
        pass
    return ("cpu", "cpu", 0, 0)


def _ram_total_mib():
    """MemTotal from /proc/meminfo in MiB; 0 if the file is unreadable."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return 0
    return 0


def probe(data_dir):
    """{backend, gpu, vram_total_mib, vram_used_mib, vram_free_mib, ram_total_mib, disk_free_mib}, cached TTL seconds."""
    with _lock:
        if time.time() - _cache["ts"] > TTL or _cache["data"] is None:
            backend, gpu, total, used = _gpu()
            _cache["ts"] = time.time()
            _cache["data"] = {"backend": backend, "gpu": gpu, "vram_total_mib": total, "vram_used_mib": used,
                              "ram_total_mib": _ram_total_mib()}
        data = dict(_cache["data"])
    data["vram_free_mib"] = max(0, data["vram_total_mib"] - data["vram_used_mib"])
    data["disk_free_mib"] = shutil.disk_usage(Path(data_dir)).free // 2**20
    return data


def free_vram_mib():
    """The free-VRAM number refreshed now (jobs check it before a load); None when the box has no GPU."""
    try:
        backend, _gpu_name, total, used = _gpu()
        return None if backend == "cpu" else max(0, total - used)
    except Exception:
        return None


def ram_mib():
    """(available, total) system RAM in MiB from /proc/meminfo, live; (None, None) where it can't be read."""
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            info[key] = int(rest.split()[0]) // 1024
        return info.get("MemAvailable"), info.get("MemTotal")
    except Exception:
        return None, None


def service_ok(url, timeout=2.0):
    """True when a borrowed app answers a plain GET (any answer under 500 counts: it's alive)."""
    with _lock:
        checked, answering = _services.get(str(url), (0.0, False))
        if time.time() - checked < SERVICE_TTL:
            return answering
    answering = False
    try:
        request = urllib.request.Request(str(url), headers={"User-Agent": "media-studio"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            answering = response.status < 500
    except Exception:
        answering = False  # refused, timed out, DNS: the app simply isn't there
    with _lock:
        _services[str(url)] = (time.time(), answering)
    return answering

