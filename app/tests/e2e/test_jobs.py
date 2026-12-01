#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E job panel: while a fake job runs, its step list advances, Elapsed ticks, the log grows, Cancel stops it.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_jobs.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

PROMPT = "a red fox in a snowy courtyard at dusk"
PLACEHOLDER = "Describe the picture — subject, light, framing. @ for ingredients…"


def main():
    box = support.Box(turnaround=False, slow=True).start()   # STUDIO_FAKE_SLOW=3: the run is long enough to watch
    harness = support.Harness(box, "jobs")
    try:
        page = harness.page
        harness.nav("image")
        harness.type(PLACEHOLDER, PROMPT)
        harness.pick_option("2 variants")
        harness.primary("Generate").click()
        page.wait_for_selector(".job[title]", timeout=30000)
        job_id = page.locator(".job[title]").first.get_attribute("title")

        def open_it():
            harness.click_job_row(job_id)
            page.wait_for_selector("#job-panel .jstep", timeout=20000)
        harness.step("click the job in the tray: the panel opens with its steps", open_it)

        def steps_running():
            steps = page.locator("#job-panel .jstep")
            assert steps.count() == 3, f"the image job shows {steps.count()} steps, expected 3"
            assert page.locator("#job-panel .jstep span.spin").count() == 1, "no step is marked as running"
            assert page.locator("#job-panel .elapsed").count() == 1, "the panel has no Elapsed line"
        harness.step("the panel shows the 3-step list with a running step and an Elapsed line", steps_running)

        def elapsed_grows():
            first = page.locator("#job-panel .elapsed").inner_text()
            page.wait_for_timeout(2200)
            second = page.locator("#job-panel .elapsed").inner_text()
            assert first != second, f"Elapsed never moved: {first!r} then {second!r}"
            assert "Elapsed" in second, f"Elapsed reads {second!r}"
        harness.step("Elapsed ticks while the job runs", elapsed_grows)

        def log_grows():
            page.locator("#job-panel details.job-log summary").click()
            page.wait_for_selector("#job-panel details.job-log[open]", timeout=10000)
            first = page.locator("#job-panel pre.job-log-body").inner_text()
            deadline = time.time() + 25
            while time.time() < deadline:
                text = page.locator("#job-panel pre.job-log-body").inner_text()
                if len(text) > len(first):
                    return
                page.wait_for_timeout(500)
            raise AssertionError(f"the log stayed at:\n{first[-300:]}")
        harness.step("the Log opens and keeps growing", log_grows)

        def steps_advance():
            deadline = time.time() + 60
            best = 0
            while time.time() < deadline:
                done = page.locator("#job-panel .jstep.done").count()
                best = max(best, done)
                if done >= 2:
                    return
                if box.api(f"/api/jobs/{job_id}")["job"]["status"] == "done" and best >= 1:
                    return
                page.wait_for_timeout(400)
            raise AssertionError(f"the step list never advanced past {best} done step(s)")
        harness.step("the step list advances (steps turn ✓ while the job runs)", steps_advance)

        def finished():
            job = box.wait_job(job_id, 90)
            assert_eq(job["status"], "done", f"the job ended {job['status']}: {job['error']}")
            page.wait_for_selector("#job-panel .chip.done", timeout=20000)
            steps = page.locator("#job-panel .jstep").count()
            assert steps == 3, f"the finished panel shows {steps} steps"
        harness.step("the panel shows the job as done with every step marked", finished)

        def durations_shown():
            # A finished panel lists each step's own duration; the total Elapsed line is a running-job line.
            assert page.locator("#job-panel .elapsed").count() == 0, "a finished panel still shows the live Elapsed line"
            times = [t.strip() for t in page.locator("#job-panel .jstep.done .jstep-time").all_inner_texts()]
            timed = [t for t in times if ":" in t]
            assert len(timed) >= 2, f"the finished steps carry no durations: {times}"
        harness.step("each finished step shows its own duration (the total Elapsed is for a running job)",
                     durations_shown)

        def cancel():
            harness.nav("image")
            harness.type(PLACEHOLDER, PROMPT)
            harness.primary("Generate").click()
            second_id = box.newest_job(job_id)      # the submit is async: wait for the job this click made
            page.wait_for_selector(f".job[title='{second_id}']", timeout=30000)
            harness.open_panel(second_id)
            page.wait_for_selector("#job-panel button:has-text('Cancel')", timeout=20000)
            page.locator("#job-panel button:has-text('Cancel')").click()
            harness.toast_text()
            job = box.wait_job(second_id, 60, want=("cancelled",))
            assert_eq(job["status"], "cancelled", "Cancel did not stop the job")
            page.reload()
            harness.open_panel(second_id)
            page.wait_for_selector("#job-panel .chip.cancelled", timeout=20000)
            page.wait_for_selector("#job-panel button:has-text('Retry')", timeout=20000)
        harness.step("Cancel stops a running job (and Retry is offered after)", cancel)

        harness.step("the job panel prints no null/undefined", lambda: harness.scan_no_null("the job panel"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
