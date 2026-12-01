#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E library: drop a file in, the creations cards, filter chips, search, favorite, an ingredient, @mention.

The library's default view is one card per creation; "drafts" switches it to the old newest-first grid of
every file (the in-between ones dimmed), which is where the tile-level checks run.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_library.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

PROMPT_PLACEHOLDER = "Describe the picture — subject, light, framing. @ for ingredients…"
ING_NAME = "name for @mentions"


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "library")
    try:
        page = harness.page
        harness.goto("#library")
        page.wait_for_selector("#lib-more", timeout=20000)

        def drop():
            harness.drop_file("red fox.png", support.png_bytes(640, 480, tone=190))
            note = harness.toast_text()
            assert "Uploaded red fox.png as an image asset" in note, f"the drop answered: {note}"
            page.wait_for_selector(".creations .creation", timeout=20000)
            assert "red fox.png" in page.locator(".creations .creation").first.inner_text(), \
                "the new file's creation card is not named for it"
        harness.step("drag a file onto the page: it uploads into the library", drop)
        asset = box.api("/api/assets?kind=image&limit=1")["assets"][0]
        assert asset["id"].endswith("red-fox-u"), f"the uploaded asset id is {asset['id']!r}"

        def chips():
            page.locator(".lib-bar button.chip:has-text('image')").click()
            page.wait_for_timeout(700)
            cards = page.locator(".creations .creation")
            assert cards.count() == 1, f"the image filter shows {cards.count()} creations"
            page.locator(".lib-bar button.chip:has-text('video')").click()
            page.wait_for_timeout(700)
            assert page.locator(".creations .creation").count() == 0, "the video filter shows creations it shouldn't"
            page.locator(".lib-bar button.chip:has-text('all')").click()
            page.wait_for_timeout(700)
            assert page.locator(".creations .creation").count() == 1, "the all filter lost the creation"
        harness.step("filter chips narrow the cards (image / video / all)", chips)

        def search():
            harness.field("Search prompts, tags, names…").fill("red fox")
            page.wait_for_timeout(900)
            cards = page.locator(".creations .creation")
            assert cards.count() == 1, f"the search shows {cards.count()} creations"
            harness.field("Search prompts, tags, names…").fill("nothing matches this")
            page.wait_for_timeout(900)
            assert page.locator(".creations .creation").count() == 0, "a hopeless search still lists creations"
            harness.field("Search prompts, tags, names…").fill("")
            page.wait_for_timeout(900)
        harness.step("search by name finds it (and a bad search finds nothing)", search)

        def favorite():
            page.locator(".creations .creation .thumb").first.click()
            page.wait_for_selector("#detail button:has-text('Favorite')", timeout=15000)
            page.locator("#detail button:has-text('Favorite')").click()
            page.wait_for_selector("#detail .chip.done:has-text('favorite')", timeout=15000)
            assert_eq(box.api(f"/api/assets/{asset['id']}")["asset"]["favorite"], 1, "the API did not record the favorite")
            harness.goto("#library")
            page.wait_for_selector(".creations .creation .thumb .fav", timeout=20000)
            page.locator(".lib-bar button.chip:has-text('favorites')").click()
            page.wait_for_timeout(700)
            assert page.locator(".creations .creation").count() == 1, "the favorites chip lost the creation"
            page.locator(".lib-bar button.chip:has-text('all')").click()
            page.wait_for_timeout(700)
        harness.step("favorite it from the asset panel (the star shows, the chip filters it)", favorite)

        def ingredient():
            harness.goto(f"#asset/{asset['id']}")
            page.wait_for_selector("#detail button:has-text('Save ingredient')", timeout=15000)
            harness.field(ING_NAME).fill("red-fox")
            page.locator("#detail select[title='Ingredient type']").select_option("character")
            page.locator("#detail button:has-text('Save ingredient')").click()
            page.wait_for_selector("#detail .chip.done:has-text('@red-fox')", timeout=15000)
            harness.goto("#library")
            # The library keeps its filter across visits, and any filter hides the ingredient row.
            page.locator(".lib-bar button.chip:has-text('all')").click()
            page.wait_for_timeout(600)
            page.wait_for_selector(".ing-panel button.ing-card:has-text('@red-fox')", timeout=20000)
            assert "@red-fox" in page.locator(".creations .creation .creation-name").first.inner_text(), \
                "the creation card does not carry the ingredient name"
        harness.step("make it an ingredient (@red-fox shows in the library)", ingredient)

        def tiles():
            page.locator(".lib-bar button.chip:has-text('drafts')").click()
            page.wait_for_selector(".lib-grid .named-thumb", timeout=20000)
            assert page.locator(".lib-grid .named-thumb").count() >= 1, "the drafts view shows no tiles"
            assert "red-fox" in page.locator(".lib-grid .named-thumb figcaption").first.inner_text(), \
                "the library tile does not carry the ingredient name"
            page.locator(".lib-bar button.chip:has-text('drafts')").click()
            page.wait_for_selector(".creations .creation", timeout=20000)
        harness.step("the drafts toggle switches between cards and every file as tiles", tiles)

        def mention():
            harness.nav("image")
            harness.type(PROMPT_PLACEHOLDER, "a portrait of @red")
            page.wait_for_selector(".mention-picker:not([hidden]) .mention-item:has-text('@red-fox')", timeout=15000)
            page.keyboard.press("Enter")
            page.wait_for_timeout(400)
            value = harness.field(PROMPT_PLACEHOLDER).input_value()
            assert "@red-fox" in value, f"Enter left the prompt as {value!r}"
            chips = page.locator(".mention-chips .chip").all_inner_texts()
            assert "@red-fox" in chips, f"the mention chip row reads {chips}"
        harness.step("@-mention it in an image prompt (picker appears, Enter inserts it)", mention)

        harness.step("the library page prints no null/undefined", lambda: harness.scan_no_null("the Library"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
