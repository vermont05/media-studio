#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E music module: idea → Write 2 takes → two players with the song's title and lyrics → Keep.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_music.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

IDEA = "a sleepy synth-pop song about closing the shop at midnight"
PLACEHOLDER = 'An idea: "a sleepy synth-pop song about closing the shop at midnight"'
TITLE = "The Fake Fox Song"


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "music")
    try:
        page = harness.page
        harness.nav("music")

        harness.step("type an idea", lambda: harness.type(PLACEHOLDER, IDEA))

        def write():
            harness.primary("Write 2 takes").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("click Write 2 takes", write)

        job = box.wait_job(box.newest_job(), 120)
        harness.step("the job runs to done",
                     lambda: assert_eq(job["status"], "done", f"the job ended {job['status']}: {job['error']}"))

        def players():
            page.wait_for_selector(".card:has(h3)", timeout=30000)
            card = page.locator(f".card:has(h3:has-text('{TITLE}'))").first
            audio = card.locator("audio")
            assert audio.count() == 2, f"expected 2 take players under {TITLE!r}, got {audio.count()}"
            assert "take 1" in card.inner_text() and "take 2" in card.inner_text(), \
                f"the takes are not labelled:\n{card.inner_text()[:300]}"
        harness.step("two take players appear under the song title", players)

        def lyrics():
            card = page.locator(f".card:has(h3:has-text('{TITLE}'))").first
            text = card.inner_text()
            assert "92 bpm" in text, f"no bpm chip in:\n{text[:300]}"
            assert "A minor" in text, f"no keyscale chip in:\n{text[:300]}"
            card.locator("button:has-text('Lyrics')").click()
            preview = card.locator("pre.text-preview")
            body = preview.inner_text()
            assert "[Verse]" in body and "[Chorus]" in body, f"the lyrics sheet reads:\n{body[:200]}"
        harness.step("the title, bpm, keyscale and the lyric sheet are shown", lyrics)

        def keep():
            card = page.locator(f".card:has(h3:has-text('{TITLE}'))").first
            card.locator("button:has-text('Keep')").first.click()
            harness.toast_text()
            favorites = {a["id"] for a in box.api("/api/assets?favorite=1&limit=60")["assets"]}
            assert favorites & set(job["outputs"]), "the kept take is not a favorite in the library"
        harness.step("Keep one take (it becomes a favorite)", keep)

        harness.step("the panel page prints no null/undefined", lambda: harness.scan_no_null("the Music panel"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
