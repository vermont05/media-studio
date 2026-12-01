#!/usr/bin/env python3
"""Review gate: a demo job pauses as "waiting", the queue keeps running other jobs, an answer resumes it.
Plus the step machinery: manifest steps walk todo→running→done through the pause and the resume, the
typical_seconds/eta_seconds the UI reads, the /log?after= tail, and cancel stopping a running job.

Run from the repo root:  python3 tests/review_test.py
(port 8097, temp data dir; kills only the server it started.)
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
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def get_json(path):
    status, body = request(path)
    assert status == 200, f"GET {path} -> {status}: {body[:200]}"
    return json.loads(body)


def post_json(path, payload):
    status, body = request(path, data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"}, method="POST")
    return status, json.loads(body)


def wait_for(job_id, statuses, tries=160):
    for _ in range(tries):
        job = get_json(f"/api/jobs/{job_id}")["job"]
        if job["status"] in statuses:
            return job
        time.sleep(0.25)
    raise AssertionError(f"job {job_id} never reached {statuses} (last: {job['status']} {job.get('error')})")


def step_map(job):
    return {str(s.get("name")): s for s in job.get("steps") or []}


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-review-"))
    print(f"== temp dir: {tmp}")
    data_dir = tmp / "data"
    data_dir.mkdir()
    cfg = data_dir / "box.toml"
    slow_runner = tmp / "fake_slow.py"   # --slow: a run lasts ~8 s, so a mid-run cancel can land
    slow_runner.write_text(
        "import runpy, sys\n"
        "sys.argv.append('--slow')\n"
        f"runpy.run_path({str(ROOT / 'tests' / 'fake_runner.py')!r}, run_name='__main__')\n")
    cfg.write_text(f'data_dir = "{data_dir}"\nport = {PORT}\n\n'
                   f'[runtimes.fake]\npython = "{sys.executable}"\nrunner = "{slow_runner}"\n')

    server_log = open(data_dir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(cfg)],
                            cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
    ok = False
    try:
        status = 0
        for _ in range(60):
            time.sleep(0.25)
            status, _ = request("/api/box")
            if status == 200:
                break
        assert status == 200, "the server never answered /api/box"

        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text_ask",
                                              "text": "the paused dog"})
        assert status == 200, f"ask job -> {status}: {res}"
        ask = res["job"]
        print(f"== ask job {ask['id']} queued")
        assert [s["name"] for s in ask["steps"]] == ["Load model", "Generate", "Save", "Review"], ask["steps"]
        assert all(s["state"] == "todo" for s in ask["steps"]), ask["steps"]

        ask = wait_for(ask["id"], ("waiting", "done", "failed"))
        assert ask["status"] == "waiting", f"ask job ended {ask['status']}: {ask['error']}"
        review = (ask.get("meta") or {}).get("review")
        assert review and review["actions"] == ["approve", "redo"], f"meta.review is {review}"
        assert "paused dog" in review["title"], review
        print(f"== job is waiting: title={review['title']!r} actions={review['actions']}")

        steps = step_map(ask)
        assert set(steps) >= {"Load model", "Generate", "Save", "Review"}, list(steps)
        assert steps["Load model"]["state"] == "done", steps["Load model"]
        assert steps["Generate"]["state"] == "done", steps["Generate"]
        assert steps["Save"]["state"] == "done", steps["Save"]
        assert steps["Review"]["state"] == "running", steps["Review"]
        assert all(steps[n].get("started") for n in ("Load model", "Generate", "Save", "Review")), steps
        assert steps["Load model"].get("finished") and steps["Generate"].get("finished"), steps
        print(f"== steps through the pause: "
              f"{[(s['name'], s['state']) for s in ask['steps']]}")

        assert len(review["images"]) == 4, review["images"]
        labels = []
        for image_id in review["images"]:
            asset = get_json(f"/api/assets/{image_id}")["asset"]
            assert asset["kind"] == "image", asset
            labels.append((asset.get("meta") or {}).get("label"))
        assert labels == ["front", "left", "back", "right"], labels
        print(f"== review images are the four demo tiles: {labels}")

        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text",
                                              "text": "the runner keeps the queue moving"})
        assert status == 200, f"runner job -> {status}: {res}"
        runner = res["job"]
        runner = wait_for(runner["id"], ("done", "failed"))
        assert runner["status"] == "done", f"runner ended {runner['status']}: {runner['error']}"
        ask = get_json(f"/api/jobs/{ask['id']}")["job"]
        assert ask["status"] == "waiting", f"the parked job moved to {ask['status']} on its own"
        print(f"== runner job {runner['id']} finished while {ask['id']} parked (queue not blocked)")

        tail = get_json(f"/api/jobs/{runner['id']}/log?after=0")
        assert tail["text"], "the job log came back empty"
        assert "running demo-model" in tail["text"], tail["text"][:200]
        assert tail["offset"] > 0, tail
        assert tail["size"] >= tail["offset"], tail
        again = get_json(f"/api/jobs/{runner['id']}/log?after={tail['offset']}")
        assert again["text"] == "", f"the tail repeated text at the offset: {again['text'][:120]}"
        assert again["offset"] == tail["offset"], again
        print(f"== /log?after works: {len(tail['text'])} chars, offset {tail['offset']}, "
              f"{len(again['text'])} new")

        status, res = post_json(f"/api/jobs/{ask['id']}/review", {"action": "banana"})
        assert status == 422, f"banana accepted: {status} {res}"
        status, res = post_json(f"/api/jobs/{runner['id']}/review", {"action": "approve"})
        assert status == 422, f"a done job answered: {status} {res}"
        print("== bad answers rejected: unknown action, not-waiting job")

        status, res = post_json(f"/api/jobs/{ask['id']}/review", {"action": "approve"})
        assert status == 200, f"approve -> {status}: {res}"
        print(f"== answered approve; job status now {res['job']['status']}")

        ask = wait_for(ask["id"], ("done", "failed"))
        assert ask["status"] == "done", f"resumed job ended {ask['status']}: {ask['error']}"
        meta = ask.get("meta") or {}
        assert "review" not in meta, f"meta.review survived: {meta}"
        assert meta.get("review_choice", {}).get("action") == "approve", meta
        assert len(ask["outputs"]) == 5, ask["outputs"]  # the 4 review tiles + the finished text
        out = get_json(f"/api/assets/{ask['outputs'][-1]}")["asset"]
        assert out["kind"] == "text", out
        for s in ask["steps"]:
            assert s["state"] == "done" and s.get("finished"), s
        print(f"== job resumed via continuation, done: output {out['id']}, "
              f"review_choice={meta['review_choice']['action']}, "
              f"steps {[(s['name'], s['state']) for s in ask['steps']]}")

        runner = get_json(f"/api/jobs/{runner['id']}")["job"]
        typical = {s["name"]: s.get("typical_seconds") for s in runner["steps"]}
        assert all(typical.get(n) is not None for n in ("Load model", "Generate", "Save")), typical
        assert runner["eta_seconds"] == 0.0, runner["eta_seconds"]
        print(f"== typical_seconds from past jobs: {typical}, eta when done: {runner['eta_seconds']}")

        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text",
                                              "text": "cancel me mid-run"})
        assert status == 200, f"cancel job -> {status}: {res}"
        slow = res["job"]
        running = wait_for(slow["id"], ("running", "done", "failed", "cancelled"))
        assert running["status"] == "running", f"the cancel job ended {running['status']} before we cancelled it"
        # the same request again while it runs: the server hands back the running job instead of a twin
        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text", "text": "cancel me mid-run"})
        assert status == 200 and res["job"]["id"] == slow["id"] and res["job"].get("duplicate"), res
        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text", "text": "cancel me mid-run",
                                              "allow_duplicate": True})
        assert status == 200 and res["job"]["id"] != slow["id"] and not res["job"].get("duplicate"), res
        post_json(f"/api/jobs/{res['job']['id']}/cancel", {})
        print("== a duplicate submit returns the running job; allow_duplicate queues a second one")
        status, res = post_json(f"/api/jobs/{slow['id']}/cancel", {})
        assert status == 200, f"cancel -> {status}: {res}"
        cancelled = wait_for(slow["id"], ("cancelled", "done", "failed"))
        assert cancelled["status"] == "cancelled", f"cancel job ended {cancelled['status']}: {cancelled.get('error')}"
        # todo steps stay todo after a cancel (a retry would run them); the running step becomes skipped
        assert all(s["state"] in ("skipped", "failed", "done", "todo") for s in cancelled["steps"]), cancelled["steps"]
        assert any(s["state"] == "skipped" for s in cancelled["steps"]), cancelled["steps"]
        print(f"== cancel stopped the running job: status cancelled, "
              f"steps {[(s['name'], s['state']) for s in cancelled['steps']]}")

        print("== REVIEW GATE OK")
        ok = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        server_log.close()
        if not ok:
            print("-- server log --")
            print((data_dir / "server.log").read_text(errors="replace")[-2000:])
        shutil.rmtree(tmp, ignore_errors=True)
        print("== server stopped, temp dir removed")


if __name__ == "__main__":
    main()
