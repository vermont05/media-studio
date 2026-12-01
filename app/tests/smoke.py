#!/usr/bin/env python3
"""End-to-end smoke test: start the server in a subprocess, use it like the UI would, stop it.

Run from the repo root:  python3 tests/smoke.py   (uses port 8097 and a temp data dir; kills only what it started)
"""
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def request(path, data=None, headers=None, method=None):
    """A plain HTTP call; returns (status, headers, body bytes)."""
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def get_json(path):
    status, _, body = request(path)
    assert status == 200, f"GET {path} -> {status}: {body[:200]}"
    return json.loads(body)


def main():
    data_dir = Path(tempfile.mkdtemp(prefix="studio-smoke-"))
    cfg = data_dir / "box.toml"
    cfg.write_text(f'data_dir = "{data_dir}"\nport = {PORT}\n\n'
                   f'[runtimes.fake]\npython = "{sys.executable}"\nrunner = "app/tests/fake_runner.py"\n')
    print(f"== data dir: {data_dir}")
    server_log = open(data_dir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(cfg)],
                            cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
    ok = False
    try:
        box = None
        for _ in range(60):  # the port is up only once the server got past prepare()
            time.sleep(0.25)
            status, _, _ = request("/api/box")
            if status == 200:
                box = get_json("/api/box")
                break
        assert box, "the server never answered /api/box"
        print(f"== /api/box: name={box['name']} backend={box['probe']['backend']} "
              f"vram={box['probe']['vram_total_mib']}MiB modules={[m['id'] for m in box['modules']]}")
        demo = next(m for m in box["modules"] if m["id"] == "demo")
        assert demo["runnable"], f"demo not runnable: {demo['reason']}"

        status, _, body = request("/api/upload", data=PNG, method="POST",
                                  headers={"X-Filename": "smoke.png", "Content-Type": "application/octet-stream"})
        assert status == 200, f"upload -> {status}: {body[:200]}"
        png = json.loads(body)["asset"]
        print(f"== uploaded {png['id']} kind={png['kind']} bytes={len(PNG)}")

        status, _, body = request("/api/jobs", data=json.dumps({
            "module": "demo", "action": "make_text", "text": "the smoke dog jumps",
            "inputs": [png["id"]]}).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        assert status == 200, f"job create -> {status}: {body[:200]}"
        job = json.loads(body)["job"]
        print(f"== job {job['id']} status={job['status']}")

        for _ in range(120):  # the demo job fakes ~1.5 s of work
            job = get_json(f"/api/jobs/{job['id']}")["job"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.25)
        assert job["status"] == "done", f"job ended {job['status']}: {job['error']}"
        print(f"== job done: outputs={job['outputs']}")

        out = get_json(f"/api/assets/{job['outputs'][0]}")["asset"]
        assert out["parents"] == [png["id"]], f"parents are {out['parents']}, expected [{png['id']}]"
        assert out["kind"] == "text", f"kind is {out['kind']}"
        print(f"== asset {out['id']} kind={out['kind']} parents={out['parents']} (the png is its parent)")

        status, headers, body = request(f"/files/{out['id']}", headers={"Range": "bytes=0-3"})
        assert status == 206, f"Range fetch -> {status}: {body[:200]}"
        assert headers.get("Content-Range", "").startswith("bytes 0-3/"), f"Content-Range {headers.get('Content-Range')}"
        assert len(body) == 4, f"got {len(body)} bytes"
        print(f"== Range 0-3 -> 206 Content-Range={headers['Content-Range']} body={body!r}")

        print("== SMOKE OK")
        ok = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        server_log.close()
        if not ok:  # the server's own lines are the fastest way to see what broke
            print("-- server log --")
            print((data_dir / "server.log").read_text(errors="replace")[-2000:])
        shutil.rmtree(data_dir, ignore_errors=True)
        print("== server stopped, temp dir removed")


if __name__ == "__main__":
    main()
