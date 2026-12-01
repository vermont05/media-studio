#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the library's creations: one card per creation, the drafts behind it, and the History drawer.

A wizard run makes the lineage — a picture, a redraw of it, the models from it, a rig of one of those — and
the library then shows it as ONE card: the start picture, the picture the model was made from, the current
model, and "+N drafts" for the files in between. The drawer keeps a draft, makes an older model current,
and "Show drafts" lists the in-between files as tiles. The characters panel shows the same creation as one
Results card. At 390 px nothing scrolls sideways.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_drafts.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq


def nav_library(harness):
    """The library, freshly rendered (the creations view is its default)."""
    harness.goto("#m/characters")
    harness.goto("#library")
    harness.page.wait_for_selector("#lib-more", timeout=30000)


def press(page, name):
    """Press a button of the open stepper step."""
    page.locator(".step.open").get_by_role("button", name=name, exact=True).click()


def no_side_ways(harness, where):
    """A phone is 390 px wide: the page may get taller, never wider."""
    page = harness.page
    page.set_viewport_size({"width": 390, "height": 820})
    page.wait_for_timeout(400)
    wide, room = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    try:
        assert_eq(wide <= room + 1, True, f"the library scrolls sideways at 390 px in {where}: {wide} px of content, {room} px of screen")
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(300)


def main():
    box = support.Box().start()
    harness = support.Harness(box, "drafts")
    try:
        page = harness.page

        # ---------- the lineage, made on the Mesh stepper: picture → redraw → ¾ → model → rigged model ----------
        harness.goto("#library")
        harness.goto("#m/mesh")
        page.wait_for_selector(".stepper .step", timeout=30000)

        def upload():
            page.locator(".mesh-drop input.mesh-picture-input").set_input_files(
                {"name": "lineage-fox.png", "mimeType": "image/png", "buffer": support.png_bytes(640, 480, tone=70)})
            page.wait_for_selector("text=One figure.", timeout=60000)
        harness.step("the stepper takes one picture and reads it", upload)

        def redraw():
            page.locator(".step.open").get_by_role("button", name="a character", exact=True).click()
            page.locator(".step.open").get_by_role("button", name="no A-pose", exact=True).click()
            page.locator(".step.open").get_by_role("button", name="Redraw in A-pose", exact=True).click()
            page.locator(".step.open").get_by_role("button", name="keep its angle", exact=True).click()
            page.locator(".step.open .step-actions button.primary").click()      # Redraw
            page.wait_for_selector("text=Make a ¾ view", timeout=180000)
        harness.step("one redraw in A-pose (keep its angle), and it lands", redraw)

        def quarter_and_name():
            page.locator(".step.open").get_by_role("button", name="Make a ¾ view", exact=True).click()
            page.locator(".step.open .step-actions button.primary").click()      # Redraw
            page.wait_for_selector("text=One figure.", timeout=180000)           # the ¾ picture, read
            page.wait_for_timeout(2500)      # let the landing render land: a job answer repaints the open step
            # The name belongs to the Picture step's "More options", before Next: Make 3D: the from_sheet job carries it.
            page.locator(".step.open .mesh-more summary").click()
            page.locator(".step.open input[placeholder*='character']").fill("lineage fox")
        harness.step("the ¾ view, then the character's name", quarter_and_name)

        made_before = {j["id"] for j in box.api("/api/jobs?limit=80")["jobs"]}   # the redraws so far

        def generate():
            press(page, "Next: Make 3D")
            page.wait_for_selector(".step.open:has-text('Model') .jstep", timeout=40000)
        harness.step("Next: Make 3D starts the model run", generate)

        def wait_model_run():
            deadline = time.time() + 300
            while time.time() < deadline:
                fs = [j for j in box.api("/api/jobs?limit=80")["jobs"]
                      if j.get("action") == "from_sheet" and j["id"] not in made_before]
                if fs:
                    job = box.wait_job(max(fs, key=lambda j: float(j["created"]))["id"], 300)
                    assert_eq(job["status"], "done", f"the run ended {job['status']}: {job['error']}")
                    # Rigging is optional (2026-11-13): the model lands unrigged, so rig it the way the Rig step does.
                    model = next(o for o in job["outputs"]
                                 if ((box.api(f"/api/assets/{o}").get("asset") or {}).get("meta") or {}).get("label", "").lower() != "shape")
                    rig = box.api("/api/jobs", {"module": "characters", "action": "autorig", "inputs": [model]})["job"]["id"]
                    rigged = box.wait_job(rig, 300)
                    assert_eq(rigged["status"], "done", f"the rig ended {rigged['status']}: {rigged['error']}")
                    return
                time.sleep(0.5)
            assert False, "the stepper's Next: Make 3D queued no model run"
        harness.step("the model run is done", wait_model_run)

        # The model, then the Rig step's rigged copy: the creation is picture → redraw → ¾ → model → rigged model,
        # which is exactly the lineage the library has to fold into one card.

        # ---------- the library: one card, with the drafts tucked behind it ----------
        nav_library(harness)

        def one_card():
            harness.goto("#m/mesh")
            page.wait_for_selector(".mesh-card", timeout=30000)
            cards = page.locator(".mesh-card")
            assert_eq(cards.count(), 1, "the whole lineage is one Collection card")
            head = cards.first.inner_text()
            # The name given in step 2 carries onto every version of the model, the rigged one included.
            assert "lineage" in head, f"the card is named for its model:\n{head}"
            assert "Rigged character" in head, f"the card carries its kind badge:\n{head}"
            # T20: the card prints thumbnail, name, kind badge, age, +N versions — the engine rides
            # with the creation (API), not on the card.
            groups = box.api("/api/assets?kind=mesh&grouped=1&limit=40")["groups"]
            assert_eq(groups[0].get("engine"), "Pixal3D", "the creation names its engine (the API, not the card)")
            assert cards.first.locator("button:has-text('versions')").is_visible(), "the card counts its older versions"
            badge = cards.first.locator("button:has-text('versions')").inner_text()
            assert badge.startswith("+"), f"the badge reads {badge!r}"
        harness.step("one Collection card for the creation, with its +N older versions badge", one_card)

        def card_history():
            page.locator(".mesh-card button:has-text('versions')").click()
            page.wait_for_selector(".mesh-card .history .history-row", timeout=30000)
            rows = page.locator(".mesh-card .history .history-row")
            count = rows.count()
            assert count >= 2, f"the drawer lists the creation's other files ({count} rows)"
            text = rows.first.inner_text()
            assert "old" in text, f"a row says how old its file is:\n{text}"
            assert "trashed in" in text or "due for the trash" in text, f"a row says when the box will trash it:\n{text}"
        harness.step("the Collection card's history lists its older versions", card_history)

        def hidden():
            ids = [asset["id"] for asset in box.api("/api/assets?limit=200")["assets"]]
            drafts = [asset["id"] for asset in box.api("/api/assets?limit=200&drafts=1")["assets"]
                      if (asset.get("meta") or {}).get("draft")]
            assert drafts, "the redraw and the superseded models are drafts"
            assert not [item for item in drafts if item in ids], "and they are not in the default listing"
        harness.step("the drafts are hidden from the grid", hidden)

        def history():
            # A grouped mesh listing draws each model's picture on the box: it can take a minute on first
            # open (and under suite load the one request can hang "Loading…" — re-open until the grid lands).
            def open_mesh_grid():
                harness.goto("#library")                                      # the creations grid lives in the library
                page.locator(".lib-bar button.chip:has-text('mesh')").click()  # the mesh card, not the foxes
            open_mesh_grid()
            deadline = time.time() + 150
            while page.locator(".creations .creation").count() == 0 and time.time() < deadline:
                page.wait_for_timeout(2000)
                if page.locator(".creations .creation").count() == 0:
                    open_mesh_grid()
            page.wait_for_selector(".creations .creation", timeout=30000)
            page.wait_for_selector(".creations .creation .draft-badge", timeout=60000)
            page.locator(".creations .creation .draft-badge").click()
            page.wait_for_selector(".creation .history .history-row", timeout=30000)
            rows = page.locator(".creation .history .history-row")
            count = rows.count()
            assert count >= 2, f"the drawer lists the creation's other files ({count} rows)"
            text = rows.first.inner_text()
            assert "old" in text, f"a row says how old its file is:\n{text}"
            assert "trashed in" in text or "due for the trash" in text, f"a row says when the box will trash it:\n{text}"
        harness.step("History lists the drafts with their age and trash date", history)

        def keep_one():
            redraw_row = page.locator(".creation .history .history-row").last   # the oldest file: the redraw
            assert "image" in redraw_row.inner_text(), f"the oldest draft should be the redraw picture: {redraw_row.inner_text()}"
            redraw_row.locator("button:has-text('Keep')").click()
            page.wait_for_selector(".creation .history .history-row button:has-text('Unkeep')", timeout=30000)
        harness.step("Keep pins a draft", keep_one)

        def make_current():
            if page.locator(".creation .history").count() == 0:   # keeping a draft reloaded the grid, which reopens the drawer
                page.locator(".lib-bar button.chip:has-text('mesh')").click()
                page.wait_for_selector(".creations .creation .draft-badge", timeout=30000)
                page.locator(".creations .creation .draft-badge").click()
            page.wait_for_selector(".creation .history .history-row", timeout=30000)
            rows = page.locator(".creation .history .history-row")
            target = rows.filter(has=page.locator("button:has-text('Make current')")).first
            target.locator("button:has-text('Make current')").click()
            page.wait_for_selector("#toast .message:has-text('current')", timeout=30000)
            nav_library(harness)
            head = page.locator(".creations .creation .creation-name").inner_text()
            assert "Rigged" not in head, f"the older model is the card's output now: {head!r}"
        harness.step("Make current moves an older model to the front", make_current)

        def show_drafts():
            page.locator(".lib-bar button.chip:has-text('drafts')").last.click()
            page.wait_for_selector(".lib-grid .named-thumb.draft", timeout=30000)
            dimmed = page.locator(".lib-grid .named-thumb.draft")
            assert dimmed.count() >= 1, "the drafts show as tiles"
            opacity = page.evaluate(
                "() => getComputedStyle(document.querySelector('.lib-grid .named-thumb.draft')).opacity")
            assert float(opacity) < 0.8, f"a draft tile is dimmed, not a normal tile (opacity {opacity})"
            assert page.locator(".lib-grid .named-thumb:not(.draft)").count() >= 1, "the kept files are normal tiles"
        harness.step("Show drafts lists the in-between files, dimmed", show_drafts)

        def back_to_creations():
            page.locator(".lib-bar button.chip:has-text('drafts')").last.click()
            page.wait_for_selector(".creations .creation", timeout=30000)
            assert_eq(page.locator(".creations .creation").count(), 1, "one card again")
        harness.step("the toggle goes back to one card per creation", back_to_creations)

        def search():
            page.locator(".lib-bar input[type=text]").fill("lineage-fox")
            page.wait_for_timeout(900)
            assert_eq(page.locator(".creations .creation").count(), 1, "search finds the creation (this box holds one)")
            page.locator(".lib-bar input[type=text]").fill("nothing-matches-this")
            page.wait_for_timeout(900)
            assert_eq(page.locator(".creations .creation").count(), 0, "and a bad search finds nothing")
            page.locator(".lib-bar input[type=text]").fill("")
            page.wait_for_timeout(900)
        harness.step("search works on the creation cards", search)

        def collection_one_card():
            harness.goto("#m/mesh")
            page.wait_for_selector(".mesh-card", timeout=30000)
            cards = page.locator(".mesh-card")
            assert_eq(cards.count(), 1, f"the Collection is one card per creation: {cards.count()} cards")
            # This box holds exactly one creation: the stepper's (its current was moved on two steps above).
            group = box.api("/api/assets?kind=mesh&limit=30&grouped=1")["groups"][0]
            assert group["asset"]["meta"]["label"] in cards.first.inner_text(), \
                "the Collection card is not the creation's current model"
            cards.first.locator("button:has-text('versions')").click()
            page.wait_for_selector(".mesh-card .history .history-row", timeout=30000)
        harness.step("the Collection shows one card, with its older versions", collection_one_card)

        harness.step("the library has no sideways scroll at 390 px",
                     lambda: no_side_ways(harness, "the creations grid"))
        harness.step("the library page prints no null/undefined", lambda: harness.scan_no_null("the Library"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
