#!/usr/bin/env python3
"""An uploaded GLB rigging through the characters module: a mesh asset with no turnaround run behind it
gets one from the turnaround app's /api/import-mesh on the way to "Rig it", once, and the rig lands as a
rigged mesh under it. Run against the e2e fake turnaround app on its own port — no GPU, no :8090.

Run:  python3 tests/characters_import_test.py
"""
import json
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
E2E = ROOT / "tests" / "e2e"
sys.path.insert(0, str(ROOT))

PY = "/usr/bin/python3"
TIMEOUT = 120.0


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def glb_bytes():
    """A valid, tiny glTF binary: an empty JSON chunk. The import routes validate the magic, not the triangles."""
    chunk = b"{}  "
    return b"glTF" + struct.pack("<II", 2, 12 + 8 + len(chunk)) + struct.pack("<II", len(chunk), 0x4E4F534A) + chunk


def make_config(tmp, turnaround_port):
    """box.example.toml with a temp data dir and the turnaround service pointed at the fake app."""
    text = (ROOT / "tests" / "box.example.toml").read_text()
    text = text.replace('data_dir = "data"', f'data_dir = "{tmp / "data"}"', 1)
    text = text.replace('min_free_vram_mib = 8000', 'min_free_vram_mib = 1', 1)
    text = text.replace('url = "http://127.0.0.1:8090"', f'url = "http://127.0.0.1:{turnaround_port}"', 1)
    (tmp / "box.toml").write_text(text)
    return tmp / "box.toml"


def request(path, port, payload=None, raw=None, headers=None, method=None):
    data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                     headers=headers or ({"Content-Type": "application/json"} if payload else {}))
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        note = error.read().decode("utf-8", "replace")[:300]
        raise SystemExit(f"{method or ('POST' if payload else 'GET')} {path} -> {error.code}: {note}")


def await_http(url, seconds):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status < 500:
                    return
        except Exception:
            time.sleep(0.25)
    raise SystemExit(f"service never answered: {url}")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-import-"))
    turnaround_port, studio_port = free_port(), free_port()
    log = open(tmp / "turnaround.log", "wb")
    fake = subprocess.Popen([PY, "-I", str(E2E / "fake_turnaround.py"), "--port", str(turnaround_port),
                             "--work", str(tmp / "turnaround"), "--mixamo-limit", "1"], stdout=log, stderr=subprocess.STDOUT)
    app_log = open(tmp / "server.log", "wb")
    studio = subprocess.Popen([PY, "-m", "studio.server", "--config", str(make_config(tmp, turnaround_port)),
                              "--host", "127.0.0.1", "--port", str(studio_port)], cwd=str(ROOT),
                             stdout=app_log, stderr=subprocess.STDOUT)
    failed = None
    try:
        await_http(f"http://127.0.0.1:{turnaround_port}/", 20)
        await_http(f"http://127.0.0.1:{studio_port}/api/box", 40)

        print("== (a) an uploaded GLB is a mesh asset with no turnaround run")
        asset = request("/api/upload", studio_port, raw=glb_bytes(), method="POST",
                        headers={"X-Filename": "hero.glb", "Content-Type": "application/octet-stream"})["asset"]
        if asset["kind"] != "mesh":
            raise SystemExit(f"the upload is a {asset['kind']} asset, not a mesh")
        if (asset.get("meta") or {}).get("turnaround_run"):
            raise SystemExit("a fresh upload already has a turnaround run")

        print("== (b) 'Rig it' on it imports the model as a run of its own, then rigs it")
        job = request("/api/jobs", studio_port, {"module": "characters", "action": "autorig",
                                                 "inputs": [asset["id"]], "prompt": "hero"})["job"]
        deadline = time.time() + TIMEOUT
        while True:
            row = request(f"/api/jobs/{job['id']}", studio_port)["job"]
            if row["status"] in ("done", "failed"):
                break
            if time.time() > deadline:
                raise SystemExit(f"the job never finished: {row['status']}")
            time.sleep(0.4)
        if row["status"] != "done":
            raise SystemExit(f"the rig job failed: {row.get('error')}")
        made = [request(f"/api/assets/{item}", studio_port)["asset"] for item in row["outputs"]]
        rigged = [item for item in made if (item.get("meta") or {}).get("rigged")]
        if not rigged:
            raise SystemExit(f"no rigged mesh came back: {made}")
        meta = rigged[0]["meta"]
        if meta["turnaround_run"] != "hero-import":
            raise SystemExit(f"the rig ran on the run {meta['turnaround_run']!r}, not hero-import")
        if meta["version"] != "rigged/imported.glb":
            raise SystemExit(f"the rig's model file is {meta['version']!r}")

        print(f"== (c) the import is recorded on the uploaded asset, so a second rig reuses it")
        source = request(f"/api/assets/{asset['id']}", studio_port)["asset"]["meta"]
        if source.get("turnaround_run") != "hero-import" or source.get("version") != "imported.glb":
            raise SystemExit(f"the uploaded asset's meta is {source}")
        runs = request("/api/runs", turnaround_port, method="GET")["runs"]
        imported = [item for item in runs if item["name"] == "hero-import"]
        if len(imported) != 1:
            raise SystemExit(f"the fake app lists {len(imported)} import runs")
        if imported[0]["status"] != "done" or [v["file"] for v in imported[0]["versions"]] != ["imported.glb"]:
            raise SystemExit(f"the import run describes as {imported[0]}")

        print("== (d) a second 'Rig it' reuses the same run (one import per model)")
        again = request("/api/jobs", studio_port, {"module": "characters", "action": "autorig",
                                                   "inputs": [asset["id"]], "prompt": "hero",
                                                   "allow_duplicate": True})["job"]
        deadline = time.time() + TIMEOUT
        while True:
            second = request(f"/api/jobs/{again['id']}", studio_port)["job"]
            if second["status"] in ("done", "failed"):
                break
            if time.time() > deadline:
                raise SystemExit(f"the second rig job never finished: {second['status']}")
            time.sleep(0.4)
        if second["status"] != "done":
            raise SystemExit(f"the second rig job failed: {second.get('error')}")
        runs = request("/api/runs", turnaround_port, method="GET")["runs"]
        names = [item["name"] for item in runs if str(item["name"]).endswith("-import")]
        if len(names) != 1:
            raise SystemExit(f"the second rig made a second import run: {names}")

        print("== CHARACTERS IMPORT TEST OK")
    except BaseException as error:
        failed = error
        print(f"== FAILED: {type(error).__name__}: {error}")
        print("--- server log ---")
        app_log.flush()
        log.flush()
        print(Path(app_log.name).read_text(errors="replace")[-3000:])
    finally:
        for proc in (studio, fake):
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log.close()
        app_log.close()
        subprocess.run(["rm", "-rf", str(tmp)], check=False)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
