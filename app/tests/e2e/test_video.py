#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E video module: an image from the library → the asset panel's action button → animate → a clip.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_video.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "video")
    try:
        page = harness.page
        harness.goto()

        def drop():
            harness.drop_file("first-frame.png", support.png_bytes(640, 480, tone=70))
            note = harness.toast_text()
            assert "as an image asset" in note, f"the drop answered: {note}"
        harness.step("drop a picture: it lands in the library", drop)
        image = box.api("/api/assets?kind=image&limit=1")["assets"][0]

        def use_the_picture():
            harness.goto(f"#asset/{image['id']}")
            page.wait_for_selector("#detail .card:has-text('Use this asset') button", timeout=15000)
            page.locator("#detail button:has-text('Animate this picture → video')").click()
            page.wait_for_selector("#m-video, .view button.primary", timeout=20000)
            page.wait_for_selector(".view", timeout=20000)
            text = page.locator(".view").first.inner_text().lower()   # the form's labels render uppercase
            assert "first frame" in text and image["id"].lower() in text, \
                f"the Video panel did not open with the picture attached:\n{text[:300]}"
        harness.step("the asset panel's action button opens Video → Animate with that picture", use_the_picture)

        def write_prompt():
            page.locator(".view textarea").first.fill("the fox trots forward through the snow")
        harness.step("type the motion prompt (Animate refuses an empty one)", write_prompt)

        def animate():
            harness.submit("Animate").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("click Animate", animate)

        job = box.wait_job(box.newest_job(), 180)
        harness.step("the animate job runs to done",
                     lambda: assert_eq(job["status"], "done", f"the job ended {job['status']}: {job['error']}"))
        harness.step("the job ran on the picture from the library",
                     lambda: assert_eq((job.get("params") or {}).get("inputs"), [image["id"]],
                                       "animate used the wrong input"))

        def clip():
            page.wait_for_selector(".card-grid .card video", timeout=30000)
            cards = page.locator(".card-grid .card:has(video)")
            assert cards.count() == 1, f"expected 1 clip card, got {cards.count()}"
            src = cards.first.locator("video").get_attribute("src") or ""
            assert job["outputs"][0] in src, f"the player points at {src!r}, not at the clip the job made"
        harness.step("the clip appears in Results with a player", clip)

        def in_the_library():
            listed = {a["id"] for a in box.api("/api/assets?kind=video&limit=20")["assets"]}
            assert set(job["outputs"]) <= listed, "the clip is not in the library"
        harness.step("the clip is in the Library", in_the_library)

        harness.step("the panel page prints no null/undefined", lambda: harness.scan_no_null("the Video panel"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
