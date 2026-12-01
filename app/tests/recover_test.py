#!/usr/bin/env python3
"""Startup recovery: a job parked at a review with a continuation keeps waiting across a restart, a queued job
that never started is queued again, and anything mid-run is failed.  Run: python3 tests/recover_test.py"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studio import db, jobs  # noqa: E402


def job(job_id, status, meta=None, started=None):
    db.insert_job({"id": job_id, "module": "demo", "action": "run", "status": status, "params": {},
                   "outputs": [], "meta": meta or {}, "created": 1.0, "started": started})


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-recover-"))
    db.init(str(tmp / "studio.db"))
    parked = {"review": {"title": "Check", "images": [], "actions": ["approve"]},
              "continuation": {"action": "after", "params": {}}}
    job("parked", "waiting", parked, started=1.0)
    job("parked-no-cont", "waiting", {"review": {"title": "x", "images": [], "actions": ["approve"]}}, started=1.0)
    job("queued", "queued")
    job("resumed", "queued", started=1.0)
    job("running", "running", started=1.0)
    job("done", "done", started=1.0)
    jobs.recover()
    got = {j: db.get_job(j)["status"] for j in ("parked", "parked-no-cont", "queued", "resumed", "running", "done")}
    want = {"parked": "waiting", "parked-no-cont": "failed", "queued": "queued", "resumed": "failed",
            "running": "failed", "done": "done"}
    queued = []
    while not jobs._queue.empty():
        queued.append(jobs._queue.get_nowait())
    print(got, "re-queued:", queued)
    assert got == want, f"want {want}"
    assert queued == ["queued"], queued
    print("ok")


if __name__ == "__main__":
    main()
