#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E image module: prompt → intent → Generate with 2 variants → Keep/dismiss → Reuse → lightbox.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_image.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

PROMPT = "a red fox in a snowy courtyard at dusk"
PLACEHOLDER = "Describe the picture — subject, light, framing. @ for ingredients…"


def main():
    box = support.Box(turnaround=False).start()
    harness = None
    try:
        harness = support.Harness(box, "image")
        page = harness.page

        harness.step("open the Image panel and watch the intent call", lambda: (
            harness.watch("/api/intent"), harness.nav("image")))

        def type_prompt():
            harness.type(PLACEHOLDER, PROMPT)
            hits = harness.count_requests("/api/intent")
            assert hits == 1, f"the intent call fired {hits} times while typing, expected exactly 1"
        harness.step("type a prompt (intent fires exactly once)", type_prompt)

        def choose_variants():
            harness.pick_option("2 variants")
        harness.step("choose 2 variants", choose_variants)

        def run():
            harness.primary("Generate").click()
            page.wait_for_selector(".jstep", timeout=30000)   # the panel's step list appears
        harness.step("click Generate", run)

        job = box.wait_job(box.newest_job(), 120)
        harness.step("the job runs to done",
                     lambda: assert_eq(job["status"], "done", f"the job ended {job['status']}: {job['error']}"))

        def results():
            page.wait_for_selector(".card-grid .card img", timeout=30000)
            cards = page.locator(".card-grid .card")
            assert cards.count() == 2, f"expected 2 variant cards, got {cards.count()}"
        harness.step("both variants appear in Results", results)

        outputs = set(job["outputs"])

        def keep():
            page.locator(".card-grid .card button:has-text('Keep')").first.click()
            page.wait_for_timeout(1200)
            favorites = {a["id"] for a in box.api("/api/assets?favorite=1&limit=60")["assets"]}
            assert favorites & outputs, "the kept variant is not a favorite in the library"
        harness.step("Keep one variant (it becomes a favorite)", keep)

        def dismiss():
            page.locator(".card-grid .card button[title='Dismiss this variant']").first.click()
            page.wait_for_timeout(1200)
            cards = page.locator(".card-grid .card")
            assert cards.count() == 1, f"after dismissing, expected 1 card, got {cards.count()}"
            listed = {a["id"] for a in box.api("/api/assets?kind=image&limit=60")["assets"]}
            favorites = {a["id"] for a in box.api("/api/assets?favorite=1&limit=60")["assets"]}
            hidden = outputs - listed
            assert len(hidden) == 1, f"expected exactly the dismissed variant hidden, {hidden}"
            assert not (hidden & favorites), "the variant that stayed is the one that vanished"
        harness.step("Dismiss the other variant (it leaves Results and the library)", dismiss)

        def reuse():
            page.locator(".card-grid .card button:has-text('Reuse')").first.click()
            page.wait_for_timeout(500)
            value = harness.field(PLACEHOLDER).input_value()
            assert value == PROMPT, f"Reuse refilled the prompt with {value!r}"
        harness.step("Reuse refills the form", reuse)

        def lightbox():
            page.locator(".card-grid .card button[title='Click to zoom 1:1']").first.click()
            page.wait_for_selector(".lightbox-back .lb-pane img", timeout=15000)
            page.keyboard.press("Escape")
            page.wait_for_selector(".lightbox-back", state="detached", timeout=10000)
        harness.step("click the image → lightbox opens, Esc closes", lightbox)

        harness.step("the panel page prints no null/undefined", lambda: harness.scan_no_null("the Image panel"))
        return harness.finish()
    finally:
        if harness:
            box.stop()
        else:
            box.stop()


if __name__ == "__main__":
    sys.exit(main())
