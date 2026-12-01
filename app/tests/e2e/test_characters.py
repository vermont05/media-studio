#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E characters module against the fake turnaround app: the one-picture A-pose note, the 4-view sheet
through its pose review (4 big pictures, zoom, Approve) to imported meshes, the Redo path, and Retry of a
failed job from the tray.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_characters.py
"""
import json
import time
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

ING_NAME = "name for @mentions"


def kill_runs(box, fail):
    request = urllib.request.Request(f"http://127.0.0.1:{box.turnaround_port}/test/kill-runs",
                                     data=json.dumps({"fail": fail}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def form_generate(harness):
    """Press the Generate form's own submit. The wizard's picture tab carries a primary "Generate" above it, so the
    form's is the last one on the page."""
    harness.submit("Generate").click()


def open_advanced(harness):
    """This test drives the whole Generate form, which lives under "All options (advanced)". Opening it means clicking
    the summary only when it is closed — a click toggles, and the panel is not remounted between a step of this test,
    so the box is often already open from the step before."""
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
    sheet = harness.page.locator(".chip.kind a").first.inner_text()
    assert sheet.startswith("a-") or len(sheet) > 4, f"the sheet chip reads {sheet!r}"
    return sheet


def main():
    box = support.Box().start()
    harness = support.Harness(box, "characters")
    try:
        page = harness.page
        harness.nav("characters")

        # ---------- (a) one picture + "As drawn" → Pixal3D straight from the picture: no A-pose redraw, no review ----------
        pick_sheet(harness, "solo-fox.png", support.png_bytes(640, 480, tone=60))
        harness.field("the run name").fill("solo fox")
        harness.pick_option("As drawn")

        def go_a():
            form_generate(harness)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(a) Generate a one-picture sheet with As drawn", go_a)
        done_a = box.wait_job(box.newest_job(), 150, want=("done", "failed", "waiting"))
        harness.step("(a) the run finishes without an A-pose review and imports a model",
                     lambda: assert_eq(done_a["status"], "done", f"the job ended {done_a['status']}: {done_a['error']}"))

        def drawn_a():
            assert_eq(done_a["params"]["pose"], "drawn", "the job must keep the pose the user chose")
            with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
                runs = json.loads(response.read())
            runs = runs.get("runs", runs) if isinstance(runs, dict) else runs
            run = next(r for r in runs if str(r.get("name", "")).startswith("solo-fox"))
            assert_eq(run.get("pose"), "drawn", "the turnaround run must be as drawn, not an A-pose redraw")
        harness.step("(a) the turnaround run is as drawn (no A-pose redraw)", drawn_a)

        # ---------- (b) a 4-view sheet → review with 4 big pictures → zoom → Approve → meshes ----------
        harness.nav("characters")
        pick_sheet(harness, "four-fox.png", support.png_bytes(1400, 900, tone=140))
        harness.field("the run name").fill("four fox")
        harness.pick_option("A-pose (arms out, rigged)")   # the form keeps (a)'s "As drawn"

        def go_b():
            form_generate(harness)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(b) Generate a 4-view sheet", go_b)
        job_b = box.wait_job(box.newest_job(done_a["id"]), 120, want=("waiting",))

        def open_review():
            page.wait_for_selector("#toast button:has-text('Review')", timeout=20000)
            page.locator("#toast button:has-text('Review')").last.click()
            page.wait_for_selector(".review-dialog", timeout=20000)
        harness.step("(b) the tray's toast opens the review dialog", open_review)

        def four_pictures():
            # The pictures are the run's pose views: give the first one time to decode before measuring.
            page.wait_for_function("""() => {
                const img = document.querySelector('.review-dialog .lb-pane img');
                return !!img && img.naturalWidth > 0;
            }""", timeout=20000)
            counter = page.locator(".review-dialog .lb-pane ~ .row span, .review-dialog .mono-sm").first
            assert "1 / 4" in counter.inner_text(), f"the pager reads {counter.inner_text()!r}"
            card = page.locator(".review-dialog .lb-pane").bounding_box()
            assert card and card["height"] >= 250, \
                f"the review card is only {card and round(card['height'])} px tall (the card is too small)"
            picture = page.locator(".review-dialog .lb-pane img").bounding_box()
            assert picture and picture["height"] >= 100, \
                f"the review picture is only {picture and round(picture['height'])} px tall"
        harness.step("(b) the review shows 4 large pictures (1 / 4)", four_pictures)

        def whole_picture():   # the user: "it did not show the full character, it was cropped"
            page.wait_for_function("() => { const i = document.querySelector('.review-dialog .lb-pane img');"
                                   " return i && i.complete && i.naturalWidth > 0; }", timeout=10000)
            box_img, box_pane = page.evaluate("""() => {
                const i = document.querySelector('.review-dialog .lb-pane img'), r = i.getBoundingClientRect(),
                      q = i.closest('.lb-pane').getBoundingClientRect();
                return [[r.top, r.bottom, r.left, r.right], [q.top, q.bottom, q.left, q.right]]; }""")
            inside = (box_img[0] >= box_pane[0] - 1 and box_img[1] <= box_pane[1] + 1
                      and box_img[2] >= box_pane[2] - 1 and box_img[3] <= box_pane[3] + 1)
            assert inside, f"the picture {box_img} spills out of its frame {box_pane}: it is cropped"
        harness.step("(b) the whole picture fits in the review frame (nothing cropped)", whole_picture)

        def zoom():
            page.locator(".review-dialog .lb-pane").click()
            page.wait_for_selector(".review-dialog .lb-pane.zoomed", timeout=10000)
            page.keyboard.press("ArrowRight")
            page.wait_for_selector(".review-dialog .lb-pane:not(.zoomed)", timeout=10000)
            counter = page.locator(".review-dialog .lb-pane ~ .row span, .review-dialog .mono-sm").first
            assert "2 / 4" in counter.inner_text(), f"paging left the pager at {counter.inner_text()!r}"
        harness.step("(b) clicking a picture zooms it, → pages to the next", zoom)

        def approve_b():
            page.locator(".review-dialog button:has-text('Approve')").click()
            page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
        harness.step("(b) Approve", approve_b)
        done_b = box.wait_job(job_b["id"], 150)
        harness.step("(b) the run finishes and imports its models",
                     lambda: assert_eq(done_b["status"], "done", f"the job ended {done_b['status']}: {done_b['error']}"))

        def meshes():
            # T19: the wizard's Results grid is gone — imported meshes surface as Collection cards (#m/mesh)
            harness.goto("#m/mesh")
            page.wait_for_selector(".mesh-card", timeout=60000)
            text = " ".join(page.locator(".mesh-card").all_inner_texts())
            meshes = [m for m in box.api("/api/assets?kind=mesh&limit=30")["assets"]
                      if (m.get("meta") or {}).get("turnaround_run")]
            assert meshes, "no turnaround mesh landed in the library"
            # Collection cards are labelled with the run's name, not the asset id.
            labels = [(m.get("meta") or {}).get("label") for m in meshes]
            assert any(label and label in text for label in labels), \
                f"the meshes are not in the Collection ({labels}): {text[:300]}"
            meshes = box.api("/api/assets?kind=mesh&limit=30")["assets"]
            made = [m for m in meshes if (m.get("meta") or {}).get("turnaround_run")]
            assert made, "no turnaround mesh landed in the library"
            harness.goto("#library")
            page.locator(".lib-bar button.chip:has-text('mesh')").click()
            page.wait_for_timeout(700)
            page.locator(".lib-bar button.chip:has-text('drafts')").click()   # every file as a tile, drafts included
            page.wait_for_selector(".lib-grid .named-thumb", timeout=30000)
            tiles = page.locator(".lib-grid .named-thumb")
            assert tiles.count() >= 1, "the mesh is not in the Library grid"
            assert "mesh" in tiles.first.inner_text(), f"the library tile reads {tiles.first.inner_text()!r}"
        harness.step("(b) the meshes appear in the Collection and in the Library", meshes)

        # ---------- (c) the Redo path: redo the pose, a second review, then Approve ----------
        harness.nav("characters")
        pick_sheet(harness, "redo-fox.png", support.png_bytes(1400, 900, tone=210))
        harness.field("the run name").fill("redo fox")

        def go_c():
            form_generate(harness)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(c) Generate a sheet to redo", go_c)
        job_c = box.wait_job(box.newest_job(job_b["id"]), 120, want=("waiting",))

        def open_review_c():
            page.wait_for_selector("#toast button:has-text('Review')", timeout=20000)
            page.locator("#toast button:has-text('Review')").last.click()
            page.wait_for_selector(".review-dialog", timeout=20000)
        harness.step("(c) the review dialog opens again", open_review_c)

        def redo():
            page.locator(".review-dialog button:has-text('redo')").click()
            page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
        harness.step("(c) ↻ redo answers the review with a redo", redo)
        box.wait_job(job_c["id"], 120, want=("waiting",))
        meta = box.api(f"/api/jobs/{job_c['id']}")["job"].get("meta") or {}
        harness.step("(c) the redo is recorded and the run pauses at a second review",
                     lambda: assert_eq((meta.get("review_choice") or {}).get("action"), "redo",
                                        "the job did not record the redo answer"))

        def approve_c():
            page.wait_for_selector("#toast button:has-text('Review')", timeout=20000)
            page.locator("#toast button:has-text('Review')").last.click()
            page.wait_for_selector(".review-dialog", timeout=20000)
            page.locator(".review-dialog button:has-text('Approve')").click()
            page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
        harness.step("(c) Approve the second review", approve_c)
        done_c = box.wait_job(job_c["id"], 150)
        harness.step("(c) the redone run finishes and imports its models",
                     lambda: assert_eq(done_c["status"], "done", f"the job ended {done_c['status']}: {done_c['error']}"))

        # ---------- (d) a failed job, retried from the tray (and offered in the job panel) ----------
        harness.nav("characters")
        pick_sheet(harness, "retry-fox.png", support.png_bytes(1400, 900, tone=30))
        harness.field("the run name").fill("retry fox")

        def go_d():
            form_generate(harness)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(d) Generate a sheet, then kill the turnaround run", go_d)
        job_d = box.newest_job(job_c["id"])
        kill_runs(box, True)
        failed_d = box.wait_job(job_d, 120, want=("failed",))
        kill_runs(box, False)
        harness.step("(d) the job shows as failed with the turnaround's error",
                     lambda: assert_eq("fake turnaround" in (failed_d.get("error") or ""), True,
                                       f"the failure read {failed_d.get('error')!r}"))

        def panel_retry_button():
            harness.open_panel(job_d)
            page.wait_for_selector("#job-panel .chip.failed", timeout=20000)
            page.wait_for_selector("#job-panel p.message.error", timeout=10000)
            page.wait_for_selector("#job-panel button:has-text('Retry')", timeout=10000)
        harness.step("(d) the job panel offers Retry on the failed job", panel_retry_button)

        def retry_from_tray():
            if page.locator("#jobs-tray.pill").count():   # the Mesh tab keeps the tray a pill: a click opens it
                page.locator("#jobs-tray.pill .pill-btn").click()
            row = page.locator(f".job[title='{job_d}']")
            row.wait_for(timeout=20000)
            row.locator("button:has-text('Retry')").click()
            harness.toast_text()
            state = box.wait_job(job_d, 150, want=("waiting", "done"))
            if state["status"] == "waiting":   # the retried run reaches its pose review, like any A-pose run
                # The shell pops the review dialog itself, and a modal dialog sits above the tray's toast,
                # so when it is already open, answer it where it stands.
                page.wait_for_selector(".review-dialog[open], #toast button:has-text('Review')", timeout=20000)
                if page.locator(".review-dialog[open]").count() == 0:
                    page.locator("#toast button:has-text('Review')").last.click()
                    page.wait_for_selector(".review-dialog[open]", timeout=20000)
                page.locator(".review-dialog button:has-text('Approve')").click()
                page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
            done_d = box.wait_job(job_d, 150)
            assert_eq(done_d["status"], "done", f"the retried job ended {done_d['status']}: {done_d['error']}")
            harness.open_panel(job_d)
            # The panel repaints on its own second-by-second timer: give it the tick it needs.
            page.wait_for_selector("#job-panel .chip.done", timeout=20000)
            assert "done" in page.locator("#job-panel .chip").first.inner_text(), "the panel did not follow the retry"
        harness.step("(d) the tray's Retry button re-runs the failed job to done", retry_from_tray)

        # ---------- (e) "A-pose but keep perspective": Pixal3D from the picture's own camera angle ----------
        harness.nav("characters")
        pick_sheet(harness, "three-quarter-fox.png", support.png_bytes(640, 900, tone=90))
        harness.field("the run name").fill("perspective fox")
        harness.pick_option("A-pose but keep perspective (Pixal3D)")

        def form_e():
            engine = page.locator("select[title='3D method']")
            assert engine.is_disabled() and engine.input_value() == "pixal3d", "keep perspective must lock the 3D method to Pixal3D"
            assert page.get_by_text("Replace the hands", exact=True).is_visible(), "keep perspective is an A-pose: the hand options stay"
            box_ = page.locator("label", has=page.get_by_text("Replace the hands", exact=True)).locator("input[type=checkbox]")
            assert not box_.is_checked(), "hand replacement is off by default (a Mewtwo has no human hands)"
            box_.check()
            form_generate(harness)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(e) choose keep perspective: the method locks to Pixal3D, hands stay, Generate", form_e)
        job_e = box.wait_job(box.newest_job(job_d), 120, want=("waiting",))

        def sent_e():
            assert job_e["params"]["pose"] == "apose_view" and job_e["params"]["hands"], job_e["params"]
            assert job_e["params"].get("texture") == "native", f"Pixal3D's own texture is the default: {job_e['params']}"
            with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
                runs = json.loads(response.read())
            runs = runs.get("runs", runs) if isinstance(runs, dict) else runs
            run = next(r for r in runs if str(r.get("name", "")).startswith("perspective-fox"))
            assert run.get("layout") == "view", f"the turnaround run should draw in the picture's perspective: {run.get('layout')}"
        harness.step("(e) the turnaround run got pose apose_view with hands, layout view", sent_e)

        def approve_e():
            harness.open_panel(job_e["id"])
            page.wait_for_selector(".review-dialog", timeout=30000)
            page.locator(".review-dialog button:has-text('Approve')").click()
            page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
        harness.step("(e) Approve the review", approve_e)
        done_e = box.wait_job(job_e["id"], 150)
        harness.step("(e) the keep-perspective run finishes and imports its model",
                     lambda: assert_eq(done_e["status"], "done", f"the job ended {done_e['status']}: {done_e['error']}"))

        # ---------- (f) Cancel in the review popup: the job and the turnaround run both stop ----------
        harness.nav("characters")
        pick_sheet(harness, "cancel-me.png", support.png_bytes(640, 900, tone=150))
        harness.field("the run name").fill("cancel me")
        harness.pick_option("A-pose but keep perspective (Pixal3D)")
        harness.step("(f) Generate a run to cancel at its review", lambda: (form_generate(harness),
                                                                             page.wait_for_selector(".jstep", timeout=30000)))
        job_f = box.wait_job(box.newest_job(job_e["id"]), 120, want=("waiting",))

        def cancel_f():
            harness.open_panel(job_f["id"])
            page.wait_for_selector(".review-dialog", timeout=30000)
            assert page.locator(".review-dialog button:has-text('Approve')").is_visible()
            assert page.locator(".review-dialog button:has-text('Redo')").is_visible()
            page.locator(".review-dialog button:has-text('Cancel')").click()
            page.wait_for_selector(".review-dialog", state="hidden", timeout=20000)
        harness.step("(f) the review popup has Cancel next to Approve and Redo; click Cancel", cancel_f)
        done_f = box.wait_job(job_f["id"], 60, want=("cancelled",))

        def cancelled_f():
            assert_eq(done_f["status"], "cancelled", f"the job ended {done_f['status']}")
            deadline = time.time() + 15
            while True:
                with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
                    runs = json.loads(response.read())
                runs = runs.get("runs", runs) if isinstance(runs, dict) else runs
                run = next(r for r in runs if str(r.get("name", "")).startswith("cancel-me"))
                if run.get("status") == "cancelled" or time.time() > deadline:
                    break
                time.sleep(0.3)
            assert_eq(run.get("status"), "cancelled", "the turnaround run waiting on the review must be cancelled too")
        harness.step("(f) the job is cancelled and so is its turnaround run", cancelled_f)

        harness.step("the panel page prints no null/undefined",
                     lambda: harness.scan_no_null("the Characters panel"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
