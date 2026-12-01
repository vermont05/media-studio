#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the Animate view: a turnaround run's rigged model, its Clips tab playing, the Mixamo library
listing real clips with thumbnails, one retargeted onto the character, and a 2-clip export landing a new
asset under the rigged one. The rig is the real rigged GLB the turnaround app builds (served by the fake
service from a fixture), and the library is 20 real clips read from the private folder, read-only.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_animate.py
Screenshots land in /tmp/t9.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

SHOTS9 = Path("/tmp/t9")


def pick_sheet(harness, name, data):
    """Put a sheet in the library, then pick it as the Generate form's sheet (newest first). The form lives under
    "All options (advanced)", so the box is opened first."""
    harness.box.upload(name, data)
    page = harness.page
    summary = page.locator("summary:has-text('All options (advanced)')")
    if summary.evaluate("el => !el.parentElement.open"):   # a click toggles; the box may already be open
        summary.click()
    page.wait_for_selector("select[title='3D method']:visible", timeout=20000)
    page.locator("button:has-text('sheet')").first.click()
    page.wait_for_selector(".modal-back .grid .thumb", timeout=20000)
    page.locator(".modal-back .grid .thumb").nth(0).click()
    page.wait_for_selector(".modal-back", state="detached", timeout=20000)


def animate_time(page):
    """What the Animate view's mixer is playing, in seconds (the panel exposes it as animateTime())."""
    return page.evaluate("() => (window.Studio.lastAnimate && window.Studio.lastAnimate.animateTime()) || 0")


def main():
    SHOTS9.mkdir(parents=True, exist_ok=True)
    # This box has no mixamo_dir, so /api/mixamo/* proxies the clips through the (fake) turnaround app:
    # the page talks only to its own box, and the library is the 20 clips the fake exposes.
    box = support.Box(mixamo=20, mixamo_dir=None).start()
    harness = support.Harness(box, "animate")
    try:
        page = harness.page
        rigged_id = ""

        # ---------- (a) a 4-view sheet, as drawn: a model, then its rigged version ----------
        harness.nav("characters")
        harness.step("generate a 4-view sheet as drawn", lambda: (
            pick_sheet(harness, "animate-fox.png", support.png_bytes(1400, 900, tone=150)),
            harness.field("the run name").fill("animate fox"),
            harness.pick_option("As drawn"),
            harness.submit("Generate").click(),   # the form's own: the wizard's picture tab has a primary "Generate" above it
            page.wait_for_selector(".jstep", timeout=30000)))
        job_run = box.newest_job()
        done = box.wait_job(job_run, 180)
        # Rigging is optional (2026-11-13): making a model never rigs it, so rig it the way the Rig step does.
        model = next(asset["id"] for asset in box.api("/api/assets?kind=mesh&limit=60&drafts=1")["assets"]
                     if job_run in (asset.get("id") or "") and (asset.get("meta") or {}).get("label", "").lower() != "shape")
        rig_job = box.api("/api/jobs", {"module": "characters", "action": "autorig", "inputs": [model]})["job"]["id"]
        done = box.wait_job(rig_job, 180)
        harness.step("(a) the run imported a rigged model", lambda: assert_eq(
            any((asset.get("meta") or {}).get("rigged")
                for asset in box.api("/api/assets?kind=mesh&limit=60")["assets"]), True,
            f"job {job_run} ({done['status']}) imported no rigged mesh"))

        # ---------- (b) the Collection: the rigged creation first; its card body opens Animate ----------
        def results_first():
            nonlocal rigged_id
            # T20: the whole card opens the creation — the ▶ Animate link and the Open link are gone from
            # the card; T22: opening a rigged creation lands on its Preview (the player), not the flow.
            rigged = [a for a in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                      if (a.get("meta") or {}).get("rigged")]
            assert rigged, "the rig landed no rigged mesh"
            rigged_id = rigged[0]["id"]
            groups = box.api("/api/assets?kind=mesh&grouped=1&limit=40")["groups"]
            badges = [g.get("badge") for g in groups]
            rigged_at = [i for i, b in enumerate(badges) if b == "Rigged character"]
            plain_at = [i for i, b in enumerate(badges) if b != "Rigged character"]
            assert rigged_at, f"no rigged creation in the Collection: {badges}"
            assert not plain_at or max(rigged_at) < min(plain_at), f"rigged creations are not first: {badges}"
            # Under load the grid's render can beat the rig's disk write — re-render until the card shows.
            deadline = time.time() + 120
            card = None
            while time.time() < deadline:
                harness.goto("#m/mesh")
                page.wait_for_selector(".mesh-card", timeout=30000)
                hit = page.locator(f".mesh-card-name[title='{rigged_id}']")
                if hit.count():
                    card = hit
                    break
                page.wait_for_timeout(1200)
            assert card is not None, f"no card shows the rigged creation {rigged_id}"
            box_card = card.locator("xpath=..")
            assert box_card.locator("button:has-text('Open')").count() == 0, "no Open link on the card"
            assert box_card.locator("button:has-text('▶ Animate')").count() == 0, "no ▶ Animate link on the card"
            card.click()   # T22: the card body opens the creation's Preview, not the flow
            page.wait_for_selector(".mesh-preview .animate-panel", timeout=60000)
            assert not page.locator(".stepper").first.is_visible(), "the Preview stands in the stepper's page area"
        harness.step("(b) the Collection lists the rigged creation first; clicking its card opens its Preview",
                     results_first)

        # ---------- (c) the model loads and its own clips play ----------
        def clips_play():
            page.wait_for_selector(".animate-panel canvas", timeout=60000)
            page.wait_for_function("() => { const s = document.querySelector('.animate-status');"
                                   "return !!s && s.hidden; }", timeout=120000)
            page.wait_for_selector(".animate-clip", timeout=30000)
            names = [clip.inner_text() for clip in page.locator(".animate-clip").all()]
            assert len(names) >= 2, f"the Clips tab lists {names}"
            # .label renders uppercase, so compare without case.
            assert "clips" in page.locator(".animate-clips .label").inner_text().lower(), \
                "the Clips tab has no heading"
            first, second = animate_time(page), 0.0
            page.wait_for_timeout(1200)
            second = animate_time(page)
            # Clips are short and loop, so time wrapping backwards is fine: what matters is that it moved.
            assert abs(second - first) > 0.01, f"the mixer is not playing: {first} -> {second}"
            assert "s" in page.locator(".animate-time").inner_text(), "no time readout under the stage"
            page.screenshot(path=str(SHOTS9 / "1-clips-tab.png"), full_page=True)
        harness.step("(c) the Clips tab loads the rigged model and plays its first clip", clips_play)

        def pick_clip():
            walk = page.locator(".animate-clip:has-text('Walk')")
            walk.click()
            page.wait_for_function("() => [...document.querySelectorAll('.animate-clip')]"
                                   ".some(c => c.getAttribute('aria-pressed') === 'true')", timeout=20000)
            before = animate_time(page)
            page.wait_for_timeout(900)
            assert abs(animate_time(page) - before) > 0.01, "the picked clip is not playing"
            page.locator(".animate-play").click()          # Pause
            page.wait_for_selector(".animate-play:has-text('Play')", timeout=10000)
            page.locator(".animate-play").click()          # Play again
        harness.step("(c) picking another clip crossfades to it, Pause/Play work", pick_clip)

        def rest_pose():
            # "No animation" (2026-11-13): the first row stops every clip and shows the model as built
            rows = page.locator(".animate-clip-list .animate-clip")
            assert rows.first.inner_text().startswith("No animation"), f"the first row is No animation: {rows.first.inner_text()!r}"
            page.locator(".animate-rest").first.click()
            page.wait_for_timeout(400)
            assert page.locator(".animate-rest").first.get_attribute("aria-pressed") == "true", "No animation is pressed"
            playing = page.locator(".animate-clip[aria-pressed='true']").count()
            assert playing == 1, f"only No animation is pressed: {playing}"
            assert page.get_by_role("button", name="Pause").is_disabled() or page.get_by_role("button", name="Play").is_disabled(), \
                "nothing to pause in the rest pose"
            page.locator(".animate-clip:has-text('Walk')").first.click()   # back to a clip for the steps below
            page.wait_for_timeout(400)
        harness.step("(c) No animation shows the rest pose; a clip plays again after it", rest_pose)

        # ---------- (d) the Mixamo library: real clips, thumbnails, groups ----------
        def library_tab():
            page.locator(".animate-tab:has-text('Mixamo')").click()
            page.wait_for_selector(".animate-lib-row", timeout=30000)
            page.wait_for_function("() => { const img = document.querySelector('.animate-lib-thumb');"
                                   "return !!img && img.naturalWidth > 0; }", timeout=30000)
            count = page.locator(".animate-lib-head .mono-sm").first.inner_text()
            assert "20 clips" in count, f"the library reads {count!r}"
            chips = [chip.inner_text() for chip in page.locator(".animate-group-chips .chip").all()]
            assert "All" in chips and len(chips) >= 2, f"group chips read {chips}"
            page.locator(".animate-group-chips .chip").nth(1).click()
            page.wait_for_timeout(400)
            page.locator(".animate-group-chips .chip:has-text('All')").click()
            page.locator(".animate-filter[placeholder^='Filter the Mixamo']").fill("idle")
            page.wait_for_timeout(400)
            scoped = page.locator(".animate-lib-head .mono-sm").first.inner_text()
            assert "of 20 clips" in scoped, f"the filter left {scoped!r}"
            page.locator(".animate-filter[placeholder^='Filter the Mixamo']").fill("")
            page.wait_for_timeout(400)
            page.screenshot(path=str(SHOTS9 / "2-mixamo-tab.png"), full_page=True)
        harness.step("(d) the Mixamo tab lists 20 clips with thumbnails, groups and the filter", library_tab)

        def retarget():
            row = page.locator(".animate-lib-row").nth(2)
            name = row.locator(".animate-lib-row-name").inner_text()
            before = animate_time(page)
            row.click()
            page.wait_for_function("() => [...document.querySelectorAll('.animate-lib-row')]"
                                   ".some(r => r.getAttribute('aria-pressed') === 'true')", timeout=20000)
            page.wait_for_timeout(1200)
            after = animate_time(page)
            assert after != before, f"clicking {name!r} did not move the mixer ({before} -> {after})"
        harness.step("(d) clicking a library clip retargets it onto the character and plays", retarget)

        # ---------- (e) export 2 clips: a job, then a new asset under the rigged one ----------
        def export():
            boxes = page.locator(".animate-lib-check")
            boxes.nth(0).check()
            boxes.nth(1).check()
            button = page.locator("button.animate-download")
            button.wait_for(timeout=10000)
            assert "2 clips" in button.inner_text(), f"the export button reads {button.inner_text()!r}"
            button.click()
            page.wait_for_selector("#job-panel:not([hidden])", timeout=30000)
        harness.step("(e) two clips ticked → Export opens the job panel for the bake", export)
        job_export = box.newest_job(job_run, seconds=20)
        done_export = box.wait_job(job_export, 240)
        harness.step("(e) the export job runs on the turnaround app", lambda: assert_eq(
            done_export["status"], "done", f"the export job ended {done_export['status']}: {done_export['error']}"))

        def result_opens():
            # The result opens when the tray's poll reports the job done (every 2 s while jobs run).
            page.wait_for_function("() => location.hash.startsWith('#asset/')", timeout=60000)
            page.wait_for_selector(".animate-panel", timeout=60000)
            shown = page.evaluate("() => decodeURIComponent(location.hash.slice(7))")
            made = (done_export["outputs"] or [""])[-1]
            assert shown == made, f"the page shows {shown!r}, the export made {made!r}"
            asset = box.api(f"/api/assets/{made}")["asset"]
            meta = asset.get("meta") or {}
            assert_eq(asset["kind"], "mesh", "the export is not a mesh")
            assert_eq(meta.get("rigged"), True, "the exported mesh is not rigged")
            assert_eq(len(meta.get("clips") or []), 2, f"meta.clips: {meta.get('clips')}")
            assert_eq(asset.get("parents"), [rigged_id], "the exported mesh does not point at the rigged model")
            assert "2 clips" in str(meta.get("label")), f"meta.label: {meta.get('label')}"
            page.wait_for_selector("#job-panel .chip.done", timeout=30000)
            # Let the 23 MB rigged GLB finish loading so the screenshot shows the model, not the spinner.
            page.wait_for_function("() => { const s = document.querySelector('.animate-status');"
                                   "return !!s && s.hidden; }", timeout=120000)
            page.screenshot(path=str(SHOTS9 / "3-export-done.png"), full_page=True)
        harness.step("(e) the result opens as a rigged asset with its clips and parent", result_opens)

        # ---------- (f) library tiles badge rigged meshes ----------
        def badge():
            harness.goto("#library")
            page.locator(".lib-bar button.chip:has-text('mesh')").click()
            page.wait_for_timeout(700)
            page.locator(".lib-bar button.chip:has-text('drafts')").click()   # every file as a tile, drafts included
            page.wait_for_selector(".lib-grid .named-thumb", timeout=30000)
            rigged_tiles = page.locator(".lib-grid .thumb .rig")
            assert rigged_tiles.count() >= 2, f"only {rigged_tiles.count()} rigged tiles carry the badge"
        harness.step("(f) rigged meshes carry the rigged badge in the Library", badge)

        # ---------- (g) a box that has the clips itself: mixamo_dir serves the whole real library ----------
        def direct_mode():
            other = support.Box(mixamo=0, mixamo_dir=support.MIXAMO_DIR).start()
            try:
                index = other.api("/api/mixamo/index")
                assert len(index) > 2000, f"the box's own clip folder listed {len(index)} clips"
                first = index[0]["id"]
                assert_eq(len(first), 32, f"clip ids are 32 hex, got {first!r}")
                raw = other.api(f"/api/mixamo/{first}.json")
                assert_eq(raw["id"], first, "the clip file read is for another clip")
                assert "bones" in raw, "the clip file has no bone tracks"
            finally:
                other.stop()
        harness.step("(g) a box with mixamo_dir reads the whole clip folder itself", direct_mode)

        harness.step("no literal null/undefined on the Animate view",
                     lambda: harness.scan_no_null("the Animate view"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
