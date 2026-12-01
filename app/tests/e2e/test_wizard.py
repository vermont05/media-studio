#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the Characters Generate form — the whole form, in the "All options (advanced)" box.

The T16 wizard page is gone (the Mesh stepper took its flow, and test_stepper.py drives that), so what this
test keeps is everything the wizard used to guarantee about the *form itself*:
(a) the form runs a one-picture sheet as drawn → Pixal3D, no A-pose redraw;
(b) the multi-view styles you tick are the request's (Hybrid off, Inferred + Projection on → two models);
(c) at 390 px (a phone) the open advanced form has no sideways scroll.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_wizard.py
"""
import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq


def runs(box):
    with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
        data = json.loads(response.read())
    return data.get("runs", data) if isinstance(data, dict) else data


def run_named(box, slug):
    return next(r for r in runs(box) if str(r.get("name", "")).startswith(slug))


def open_advanced(harness):
    """The form lives under "All options (advanced)". Click the summary only when it is closed — a click
    toggles, and the panel is not remounted between steps, so the box is often already open."""
    page = harness.page
    summary = page.locator("summary:has-text('All options (advanced)')")
    if summary.evaluate("el => !el.parentElement.open"):
        summary.click()
    page.wait_for_selector("select[title='3D method']:visible", timeout=20000)


def pick_sheet(harness, name, data):
    harness.box.upload(name, data)   # the sheet goes into the library, the way a dropped file lands there
    open_advanced(harness)
    page = harness.page
    # The panel reopens with the last run's sheet, which renames the button "Change sheet".
    page.locator("button:has-text('sheet')").first.click()
    page.wait_for_selector(".modal-back .grid .thumb", timeout=20000)
    page.locator(".modal-back .grid .thumb").nth(0).click()      # newest first: the sheet just dropped
    page.wait_for_selector(".modal-back", state="detached", timeout=20000)


def no_side_ways(harness, where):
    """A phone is 390 px wide: the form may get taller, never wider."""
    page = harness.page
    page.wait_for_timeout(400)
    wide, room = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert_eq(wide <= room + 1, True, f"the form scrolls sideways at 390 px in {where}: {wide} px of content, {room} px of screen")


def main():
    box = support.Box().start()
    harness = support.Harness(box, "wizard")
    try:
        page = harness.page
        harness.nav("characters")

        # ---------- (a) the whole form: one picture, as drawn → Pixal3D, nothing re-posed ----------
        def form_a():
            pick_sheet(harness, "advanced-fox.png", support.png_bytes(640, 480, tone=60))
            harness.field("the run name").fill("advanced fox")
            harness.pick_option("As drawn")
            harness.submit("Generate").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(a) the advanced form runs a one-picture sheet as drawn", form_a)
        done_a = box.wait_job(box.newest_job(), 180, want=("done", "failed"))
        harness.step("(a) the form's run finishes",
                     lambda: assert_eq(done_a["status"], "done", f"the run ended {done_a['status']}: {done_a.get('error')}"))

        def sent_a():
            assert_eq(done_a["params"]["pose"], "drawn", "the form's pose choice is sent")
            run = run_named(box, "advanced-fox")
            assert_eq(run.get("engine"), "pixal3d", "one picture goes to the single-picture engine")
            assert_eq(run.get("pose"), "drawn", "the turnaround run re-poses nothing")
        harness.step("(a) the request is Pixal3D, as drawn", sent_a)

        # ---------- (b) the multi-view styles you tick are the request's ----------
        harness.nav("characters")
        def form_b():
            pick_sheet(harness, "advanced-sheet.png", support.png_bytes(1400, 900, tone=140))
            row = page.locator("div.row").filter(has=page.locator("span.label:has-text('Multi-view')")).first
            boxes = row.locator("input[type=checkbox]")
            boxes.nth(0).uncheck()          # Hybrid off
            boxes.nth(1).check()            # Inferred
            boxes.nth(2).check()            # Projection
            harness.field("the run name").fill("advanced sheet")
            harness.submit("Generate").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(b) tick Inferred + Projection, generate the sheet", form_b)
        done_b = box.wait_job(box.newest_job(done_a["id"]), 180, want=("done", "failed"))
        harness.step("(b) the sheet's run finishes",
                     lambda: assert_eq(done_b["status"], "done", f"the run ended {done_b['status']}: {done_b.get('error')}"))

        def sent_b():
            assert_eq(sorted(done_b["params"]["styles"]), ["inferred", "projection"],
                      f"the styles ticked are the request's: {done_b['params'].get('styles')}")
            run = run_named(box, "advanced-sheet")
            assert_eq(run.get("engine"), "multiview", "a sheet goes to the multi-view renderer")
            assert_eq(len(run.get("versions") or []), 2, f"one model per style ticked: {run.get('versions')}")
        harness.step("(b) the request is multi-view with exactly the two styles", sent_b)

        # ---------- (c) a phone ----------
        harness.nav("characters")
        def phone_form():
            page.set_viewport_size({"width": 390, "height": 844})
            open_advanced(harness)
        harness.step("(c) the open advanced form on a 390 px phone", phone_form)
        harness.step("(c) it fits 390 px", lambda: no_side_ways(harness, "the open advanced form"))
        page.set_viewport_size({"width": 1300, "height": 900})

        harness.step("the panel page prints no null/undefined",
                     lambda: harness.scan_no_null("the Characters advanced form"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
