#!/usr/bin/env python3
"""Residency test: intent loads, jobs reuse, idle unload, timings — all through the fake runner on port 8097.

Run from the repo root:  python3 tests/residency_test.py
Uses a temp data dir with idle_unload_seconds = 2 so the idle unload is visible; kills only what it starts.
"""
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


def request(path, data=None, headers=None, method=None):
    """A plain HTTP call; returns (status, headers, body bytes)."""
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def get_json(path):
    status, _, body = request(path)
    assert status == 200, f"GET {path} -> {status}: {body[:200]}"
    return json.loads(body)


def post_json(path, payload):
    status, _, body = request(path, data=json.dumps(payload).encode(), method="POST",
                              headers={"Content-Type": "application/json"})
    assert status == 200, f"POST {path} -> {status}: {body[:200]}"
    return json.loads(body)


def models():
    """The residency view: {model: {state, transitions, ...}} plus the probe's VRAM numbers."""
    return get_json("/api/models")


def state_of(data, model="demo-model"):
    return data["models"].get(model, {}).get("state", "disk")


def count(data, model, key):
    return data["models"].get(model, {}).get("transitions", {}).get(key, {}).get("count", 0)


def wait_state(want, timeout=20.0, model="demo-model"):
    """Poll /api/models until this model reaches one of the wanted states; returns the seen state."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = models()
        state = state_of(data, model)
        if state in want:
            return state
        time.sleep(0.25)
    return state_of(models(), model)


def job(text):
    """Create a demo job and return its id."""
    return post_json("/api/jobs", {"module": "demo", "action": "make_text", "text": text})["job"]["id"]


def wait_job(job_id, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job_row = get_json(f"/api/jobs/{job_id}")["job"]
        if job_row["status"] in ("done", "failed"):
            return job_row
        time.sleep(0.25)
    return job_row


def main():
    data_dir = Path(tempfile.mkdtemp(prefix="studio-residency-"))
    cfg = data_dir / "box.toml"
    cfg.write_text(
        f'data_dir = "{data_dir}"\nport = {PORT}\nidle_unload_seconds = 2\n\n'
        f'[runtimes.fake]\npython = "{sys.executable}"\nrunner = "app/tests/fake_runner.py"\n')
    print(f"== data dir: {data_dir}")
    server_log = open(data_dir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(cfg)],
                            cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
    ok = False
    try:
        for _ in range(60):  # the port is up only once prepare() finished
            time.sleep(0.25)
            if request("/api/box")[0] == 200:
                break
        else:
            raise AssertionError("the server never answered /api/box")

        # (a) box and UI fetches load nothing: the demo model stays on disk
        box = get_json("/api/box")
        request("/modules/demo/module.json")
        request("/web/index.html")
        get_json("/api/jobs")
        data = models()
        assert state_of(data) == "disk", f"model state after opening UIs is {state_of(data)}, expected disk"
        assert count(data, "demo-model", "disk->vram") == 0, "opening UIs started a load"
        print("== (a) /api/box + module UI fetches: model state stays disk, no load")

        # (b) intent loads: loading -> vram, and a disk->vram timing row
        answer = post_json("/api/intent", {"module": "demo"})
        assert answer["state"] in ("loading", "vram"), f"intent answered {answer['state']}"
        seen = wait_state(("vram",), timeout=20.0)
        assert seen == "vram", f"intent load ended in state {seen}"
        data = models()
        assert count(data, "demo-model", "disk->vram") == 1, "intent did not write exactly one disk->vram timing"
        print("== (b) POST /api/intent: loading -> vram, one disk->vram timing")

        # (c) a second intent inside the 10 s debounce: recorded, nothing loads
        answer = post_json("/api/intent", {"module": "demo"})
        assert answer["state"] == "vram", f"second intent answered {answer['state']}, expected vram"
        time.sleep(1.0)
        data = models()
        assert count(data, "demo-model", "disk->vram") == 1, "the debounced intent started a second load"
        assert count(data, "demo-model", "ram->vram") == 0, "the debounced intent started a load"
        print("== (c) second intent within 10 s: ignored, still one load timing")

        # (d) a job reuses the loaded model: no new load timing
        row = wait_job(job("the residency dog"))
        assert row["status"] == "done", f"job ended {row['status']}: {row['error']}"
        data = models()
        assert count(data, "demo-model", "disk->vram") == 1, "the job triggered a second disk->vram load"
        assert count(data, "demo-model", "ram->vram") == 0, "the job triggered a ram->vram load"
        asset = get_json(f"/api/assets/{row['outputs'][0]}")["asset"]
        assert asset["kind"] == "text", f"output kind is {asset['kind']}"
        print(f"== (d) job {row['id']} done reusing the vram model (no second load)")

        # (e) intent while a job runs: no load then; the queue drains with the model resident.
        # Evict first so the job's own load is visible and the idle timer can't interfere.
        answer = post_json("/api/models/demo-model/evict", {})
        assert answer["state"] == "disk", f"evict answered {answer['state']}"
        job_id = job("queued intent dog")
        seen = wait_state(("vram",), timeout=20.0)  # the job's ensure loaded it while it runs
        assert seen == "vram", f"job never loaded its model (state {seen})"
        answer = post_json("/api/intent", {"module": "demo"})
        assert answer["state"] != "loading", f"intent started a load while a job was running: {answer['state']}"
        row = wait_job(job_id)
        assert row["status"] == "done", f"second job ended {row['status']}: {row['error']}"
        data = models()
        assert count(data, "demo-model", "disk->vram") == 2, "an extra load happened during the queued intent"
        assert count(data, "demo-model", "ram->vram") == 0, "an extra load happened during the queued intent"
        assert state_of(data) == "vram", "queue drained with the model out of VRAM"
        print("== (e) intent during a running job: no load started, queue drained with the model resident")

        # (f) idle unload (idle_unload_seconds = 2): VRAM -> RAM, timed; manual evict -> disk
        seen = wait_state(("ram",), timeout=10.0)
        assert seen == "ram", f"idle unload left the model in {seen}"
        data = models()
        assert count(data, "demo-model", "vram->ram") >= 1, "idle unload wrote no vram->ram timing"
        answer = post_json("/api/models/demo-model/evict", {})
        assert answer["state"] == "disk", f"evict answered {answer['state']}"
        data = models()
        assert count(data, "demo-model", "ram->disk") >= 1, "evict wrote no ram->disk timing"
        print("== (f) idle unload: vram -> ram timed; manual evict -> disk timed")

        # (g) the models report carries medians per transition and the probe's VRAM numbers
        data = models()
        entry = data["models"]["demo-model"]["transitions"]["disk->vram"]
        assert entry["count"] >= 1 and "median_seconds" in entry and "p90_seconds" in entry, f"transitions: {entry}"
        assert 2.0 <= entry["median_seconds"] <= 8.0, f"disk->vram median {entry['median_seconds']} s (fake: 3 s)"
        assert "vram_total_mib" in data and "vram_free_mib" in data, "no probe VRAM numbers in /api/models"
        print(f"== (g) /api/models: disk->vram median={entry['median_seconds']:.2f}s p90={entry['p90_seconds']:.2f}s "
              f"vram={data['vram_total_mib']}MiB free={data['vram_free_mib']}MiB")

        print("== RESIDENCY OK")
        ok = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        server_log.close()
        # the runners are our grandchild processes: they exit when the server's stdin pipe closes;
        # give them a moment, then kill any that stayed (they're ours, so killing them is fair)
        for _ in range(20):
            pids = subprocess.run(["pgrep", "-f", "fake_runner.py"], capture_output=True, text=True).stdout.split()
            if not pids:
                break
            time.sleep(0.25)
        for pid in pids:
            try:
                subprocess.run(["kill", pid], capture_output=True)
            except OSError:
                pass
        print(f"== fake runners cleaned: {len(pids)}")
        if not ok:  # the server's own lines are the fastest way to see what broke
            print("-- server log --")
            print((data_dir / "server.log").read_text(errors="replace")[-3000:])
        shutil.rmtree(data_dir, ignore_errors=True)
        print("== server stopped, temp dir removed")


if __name__ == "__main__":
    main()
