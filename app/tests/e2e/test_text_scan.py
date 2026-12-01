#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E rule 11: no page — library, scenes, every module panel, an asset view, a job panel — prints null/undefined.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_text_scan.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

MODULES = ["image", "music", "voice", "chat", "video", "objects", "characters", "demo", "swap"]


def main():
    box = support.Box().start()
    harness = support.Harness(box, "text-scan")
    try:
        page = harness.page

        def seed():
            harness.goto()
            harness.drop_file("scan-image.png", support.png_bytes(512, 384, tone=100))
            harness.toast_text()
            box.upload("scan-audio.wav", support.wav_bytes(1))
        harness.step("put an asset in the library to view", seed)
        image = box.api("/api/assets?kind=image&limit=1")["assets"][0]

        def scan_views():
            harness.goto("#library")
            harness.scan_no_null("the Library")
            harness.goto("#scenes")
            harness.scan_no_null("the Scenes view")
            harness.goto(f"#asset/{image['id']}")
            page.wait_for_selector("#detail .card", timeout=20000)
            harness.scan_no_null(f"the asset view of {image['id']}")
        harness.step("library, scenes and an asset view print clean text", scan_views)

        def scan_modules():
            for module in MODULES:
                harness.nav(module)
                page.wait_for_timeout(500)
                harness.scan_no_null(f"the {module} panel")
        harness.step(f"every module panel ({', '.join(MODULES)}) prints clean text", scan_modules)

        def scan_job_panel():
            harness.nav("image")
            harness.type("Describe the picture — subject, light, framing. @ for ingredients…",
                         "a fox scanning for missing words")
            harness.primary("Generate").click()
            job_id = box.newest_job()
            box.wait_job(job_id, 120)
            harness.open_panel(job_id)
            page.wait_for_selector("#job-panel .jstep", timeout=20000)
            harness.scan_no_null("the job panel of a finished job")
            harness.allow_404.append("/api/jobs/nosuchjob")   # this step asks for a job that isn't there
            harness.goto("#job/nosuchjob")
            page.wait_for_timeout(900)
            harness.scan_no_null("a deep link to a job that isn't there")
            assert page.locator("#job-panel").first.is_hidden(), "a missing job left the job panel open"
        harness.step("the job panel prints clean text, open on a real job and on a missing one", scan_job_panel)

        def scan_empty():
            harness.goto("#library")
            page.evaluate("() => location.reload()")
            page.wait_for_selector("#nav-modules .nav-link", timeout=20000)
            harness.scan_no_null("the Library after a reload")
        harness.step("a reload on an empty route prints clean text", scan_empty)

        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
