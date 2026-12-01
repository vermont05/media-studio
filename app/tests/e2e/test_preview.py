#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the creation Preview (T22): clicking a result opens its preview; the flow opens only from Edit.

(a) a rigged creation finished with Done lands on its Preview: the animate player with its clip rows and
    the export links, the header (name, Rigged character badge, age, Edit, Close), its own
    #m/mesh/preview/<root> hash, and no stepper;
(b) reloading on the preview hash keeps the Preview;
(c) a card click opens the same Preview, and Edit there opens the stepper at the furthest step (Animate);
(d) an unrigged humanoid finished with "Finish without rigging" lands on a Preview that is the big 3D
    viewer with Download links and a Rig it action, no player, no stepper;
(e) Rig it opens the flow at the Rig step (step 4);
(f) a static mesh (not a character) previews as the viewer + Download, with no Rig it offered;
(g) the History's "Make current" on the unrigged version drafts the rigged one — the Preview then shows
    the unrigged model (the current model is everywhere the newest non-draft mesh);
(h) 390x844: both previews fit with no sideways scroll.
(i) the Look row on the unrigged Preview: every lighting preset, backdrop and filter applies; Normal
    restores the model's own material count and maps;
(j) Snapshot saves the current view as an image asset whose parent is the model;
(k) the Look row on the rigged player mid-animation: presets, backdrops, filters (toon on the skinned
    mesh), Normal restores, Snapshot;
(l) the chosen look comes back per viewer from localStorage;
(m) 390x844: the Look row folds to one "Look…" button, opens in place, no sideways scroll.
(n) the model quality line (T24): "Checks ✓ 4/4" on the Model step and "Checks ✓ 7/7" on the rigged
    Preview (a rigged asset reads its model's report, build + rig), opening into every check with its
    detail and the "Fixed automatically:" lines;
(o) a run whose rig stage left warnings shows "Checks ⚠ 2 warnings" and both details;
(p) a run with no report shows no line at all, on the step and in the Preview, and no error.
Screenshots (previews, Toon, Clay, Rim, Sunset+black, phone) to /tmp/t23; the quality line
(step 3 and Preview, closed and open, warning, no report) to /tmp/t24.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_preview.py
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

SHOTS = Path("/tmp/t23")
SHOTS_QA = Path("/tmp/t24")   # T24: the model quality line


def nav_mesh(harness):
    """Open the Mesh page fresh (through the library, so it is a real re-open)."""
    harness.goto("#library")
    harness.goto("#m/mesh")
    harness.page.wait_for_selector(".stepper .step", timeout=30000)


def open_step(page):
    return page.locator(".step.open").first


def press(page, name):
    """Press a button of the open step (tiles, secondaries and the primary all live there)."""
    open_step(page).get_by_role("button", name=name, exact=True).click()


def primary(page):
    return open_step(page).locator(".step-actions button.primary").first


def upload_picture(harness, name, data):
    """Step 1's drop area: the file picker it carries."""
    page = harness.page
    page.locator(".mesh-drop input.mesh-picture-input").set_input_files(
        {"name": name, "mimeType": "image/png", "buffer": data})
    page.wait_for_selector(".step.open .wiz-big img", timeout=40000)


def newest_action(box, action, after=0):
    """The newest job with this action created after `after` (the stepper starts analyze jobs between the
    ones the test presses, so asking by action is how a test finds its own)."""
    deadline = time.time() + 30
    while time.time() < deadline:
        jobs = box.api("/api/jobs?limit=80")["jobs"]
        mine = [j for j in jobs if j.get("action") == action and float(j.get("created") or 0) > after]
        if mine:
            return max(mine, key=lambda j: float(j.get("created") or 0))
        time.sleep(0.5)
    assert False, f"no job with action {action!r} after {after}"


def job_done_opening(box, action, after):
    """Wait for the job the stepper pressed: it finishes server-side, the derivation answers, the page redraws."""
    job = newest_action(box, action, after)
    finished = box.wait_job(job["id"], 240, want=("done", "failed", "cancelled"))
    assert_eq(finished["status"], "done", f"job {job['id']} ended {finished['status']}: {finished.get('error')}")
    return finished


def now_seconds(page):
    return float(page.evaluate("() => Date.now() / 1000")) - 1


def shot(page, name):
    page.screenshot(path=str(SHOTS / name), full_page=True)


def shot_qa(page, name):
    page.screenshot(path=str(SHOTS_QA / name), full_page=True)


def fake_qa(box, mode):
    """Tell the fake turnaround app what its runs report from the model quality stage (its POST /test/qa:
    "full" | "warning" | "none"). The switch is on the app's own port, not the box's API."""
    request = urllib.request.Request(f"http://127.0.0.1:{box.turnaround_port}/test/qa",
                                     data=json.dumps({"mode": mode}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def no_side_ways(harness, where):
    """A phone is 390 px wide: the page may get taller, never wider."""
    page = harness.page
    page.wait_for_timeout(400)
    wide, room = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert_eq(wide <= room + 1, True, f"the page scrolls sideways at 390 px in {where}: {wide} px of content, {room} px of screen")


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    box = support.Box().start()
    harness = support.Harness(box, "preview")
    try:
        page = harness.page
        page.set_viewport_size({"width": 1300, "height": 900})
        nav_mesh(harness)

        # ---------- (a) a rigged creation: Done lands on the Preview ----------
        def build_rigged():
            page.locator("textarea[placeholder*='cartographer']").fill("a lighthouse keeper with a paper boat")
            page.wait_for_function("() => !document.querySelector('.step.open .step-actions button.primary').disabled",
                                   timeout=10000)
            after = now_seconds(page)
            primary(page).click()
            job_done_opening(box, "generate", after)
            page.wait_for_selector("text=One figure.", timeout=120000)
            press(page, "a character")
            press(page, "an A-pose")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("keeper")
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=120000)
            press(page, "Next: Rig")
            press(page, "Automatic")
            primary(page).click()
            job_done_opening(box, "autorig", after)
            page.wait_for_selector(".step.open .animate-panel", timeout=120000)
            press(page, "Done")
        harness.step("(a) Done at step 5 lands on the creation's Preview", build_rigged)

        def rigged_preview():
            page.wait_for_selector(".mesh-preview:has-text('keeper')", timeout=90000)
            page.wait_for_selector(".mesh-preview .animate-clip-list .animate-clip", timeout=120000)
            # The Mixamo rows live in the library tab's section, hidden until the tab is opened:
            # open it, then the rows must land.
            page.locator(".mesh-preview .animate-tab:has-text('Mixamo')").click()
            page.wait_for_selector(".mesh-preview .animate-lib-row", timeout=120000)
            assert "/preview/" in page.url, f"the Preview rides its own hash: {page.url}"
            panel = page.locator(".mesh-preview .animate-panel")
            assert panel.count() == 1 and panel.first.is_visible(), "the rigged preview shows the animate player"
            assert page.get_by_text("Show bones").first.is_visible(), "the player carries Show bones"
            preview_text = page.locator(".mesh-preview").inner_text()
            for label in ("Download the rigged model", "OBJ", "Mixamo library"):
                assert label in preview_text, f"the rigged preview shows {label!r}"
            head = page.locator(".mesh-preview-head").inner_text()
            for label in ("keeper", "Rigged character", "old", "Edit", "Close"):
                assert label in head, f"the header shows {label!r}: {head[:200]!r}"
            assert page.locator(".mesh-preview-head button:has-text('Rig it')").count() == 0, \
                "a rigged creation offers no Rig it"
            assert_eq(page.locator(".mesh-preview-head button.primary").inner_text(), "Edit",
                      "Edit is the primary-looking action")
            assert not page.locator(".stepper").first.is_visible(), "no stepper while the Preview is open"
            shot(page, "preview-rigged-1300x900.png")
        harness.step("(a) the rigged Preview: player, clips, export links, header — no stepper", rigged_preview)

        # ---------- (b) reload on the preview hash keeps the Preview ----------
        def reload_keeps_preview():
            page.reload()
            page.wait_for_selector("#nav-modules .nav-link", timeout=30000)
            page.wait_for_selector(".mesh-preview .animate-clip-list .animate-clip", timeout=120000)
            assert "/preview/" in page.url, f"the reload stays on the preview hash: {page.url}"
            assert not page.locator(".stepper").first.is_visible(), "the reload opens the Preview, not the stepper"
        harness.step("(b) reloading on the preview hash keeps the Preview", reload_keeps_preview)

        # ---------- (c) a card click opens the Preview; Edit opens the stepper at the furthest step ----------
        def card_opens_preview_edit():
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card:has-text('keeper')", timeout=30000)
            page.locator(".mesh-card:has-text('keeper')").first.locator(".mesh-card-name").click()
            page.wait_for_selector(".mesh-preview .animate-clip-list .animate-clip", timeout=120000)
            assert not page.locator(".stepper").first.is_visible(), "a card click opens the Preview, not the flow"
            page.locator(".mesh-preview-head button:has-text('Edit')").click()
            page.wait_for_selector(".step.open .animate-panel", timeout=120000)
            head = page.locator(".step.open .step-head").inner_text()
            assert "Animate" in head, f"Edit opens the flow at the furthest step: {head}"
        harness.step("(c) a card opens the Preview; Edit opens the stepper at the furthest step", card_opens_preview_edit)

        # ---------- (d) an unrigged humanoid: Finish lands on the viewer Preview, with Rig it ----------
        def build_lamp():
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, "lamp.png", support.png_bytes(640, 480, tone=60))
            page.wait_for_selector("text=One figure.", timeout=120000)
            press(page, "a character")
            press(page, "an A-pose")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("brass lamp")
            after = now_seconds(page)
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=120000)
            press(page, "Finish without rigging")
        harness.step("(d) an unrigged humanoid finished at step 3 lands on the Preview", build_lamp)

        def unrigged_preview():
            page.wait_for_selector(".mesh-preview:has-text('brass lamp')", timeout=90000)
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=120000)
            assert "/preview/" in page.url, f"the Preview rides its own hash: {page.url}"
            preview_text = page.locator(".mesh-preview").inner_text()
            assert "Download the model" in preview_text, "the viewer preview offers the .glb download"
            assert "OBJ" in preview_text, "and the OBJ download"
            assert "Reset view" in preview_text, "the viewer has Reset view"
            assert page.locator(".mesh-preview .animate-panel").count() == 0, "an unrigged preview is no player"
            head = page.locator(".mesh-preview-head").inner_text()
            assert "Static mesh" in head, f"the badge says what it is: {head[:200]!r}"
            assert page.locator(".mesh-preview-head button:has-text('Rig it')").count() == 1, \
                "an unrigged humanoid offers Rig it"
            assert not page.locator(".stepper").first.is_visible(), "no stepper while the Preview is open"
            shot(page, "preview-unrigged-1300x900.png")
        harness.step("(d) the unrigged Preview: viewer, Download, Rig it — no player, no stepper", unrigged_preview)

        # ---------- (e) Rig it opens the flow at the Rig step ----------
        def rig_it_opens_step4():
            page.locator(".mesh-preview-head button:has-text('Rig it')").click()
            # The step opens after the creation's group finishes loading: wait for the Rig step's own tile.
            page.wait_for_selector(".step.open .tile:has-text('Automatic')", timeout=90000)
            head = page.locator(".step.open .step-head").inner_text()
            assert "Rig" in head, f"Rig it opens the Rig step: {head}"
            assert open_step(page).get_by_role("button", name="Automatic", exact=True).is_visible(), \
                "the Rig step is the open one, with its tiles"
        harness.step("(e) Rig it opens the flow at step 4", rig_it_opens_step4)

        # ---------- (f) a static mesh: viewer + Download, no Rig it ----------
        def build_teapot():
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, "teapot.png", support.png_bytes(640, 480, tone=200))
            page.wait_for_selector("text=One figure.", timeout=120000)
            press(page, "not a character")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("teapot pot")
            after = now_seconds(page)
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=120000)
            assert primary(page).inner_text() == "Finish"
            primary(page).click()
            page.wait_for_selector(".mesh-preview:has-text('teapot pot')", timeout=90000)
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=120000)
            head = page.locator(".mesh-preview-head").inner_text()
            assert "Rig it" not in head, "no Rig it for a non-humanoid"
            assert "null" not in head.lower(), f"the header prints the missing Rig it as text: {head!r}"
            preview_text = page.locator(".mesh-preview").inner_text()
            assert "Download the model" in preview_text and "OBJ" in preview_text, "the downloads are there"
        harness.step("(f) a static mesh previews as the viewer + Download, no Rig it", build_teapot)

        # ---------- (g) Make current on the unrigged version drafts the rig: preview shows the unrigged model ----------
        def make_current_previews_unrigged():
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card:has-text('keeper')", timeout=30000)
            card = page.locator(".mesh-card:has-text('keeper')").first
            card.locator("button:has-text('versions')").click()          # the History drawer of the creation
            page.wait_for_selector(".mesh-card .history .history-row", timeout=30000)
            card.locator(".history-actions button:has-text('Make current')").first.click()
            page.wait_for_selector("#toast:has-text('is the current one')", timeout=30000)
            page.wait_for_timeout(800)                                    # assets:changed redraws the card
            page.locator(".mesh-card:has-text('keeper')").first.locator(".mesh-card-name").click()
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=120000)
            assert page.locator(".mesh-preview .animate-panel").count() == 0, \
                "the rigged version is a draft now: the Preview shows the unrigged model"
            assert "Static mesh" in page.locator(".mesh-preview-head").inner_text(), \
                "the badge follows the model that is actually current"
            assert page.locator(".mesh-preview-head button:has-text('Rig it')").count() == 1, \
                "…and Rig it is offered again"
        harness.step("(g) a creation whose rigged version is a draft previews the unrigged model",
                     make_current_previews_unrigged)

        # ---------- (h) a phone ----------
        def phone():
            page.set_viewport_size({"width": 390, "height": 844})
            nav_mesh(harness)
            page.wait_for_selector(".mesh-card", timeout=30000)
            page.locator(".mesh-card").first.locator(".mesh-card-name").click()
            page.wait_for_selector(".mesh-preview", state="visible", timeout=60000)
            page.wait_for_timeout(600)
            no_side_ways(harness, "the Preview")
            shot(page, "preview-390x844.png")
            page.locator(".mesh-preview-head button:has-text('Close')").click()
            page.wait_for_selector(".stepper", state="visible", timeout=30000)
            no_side_ways(harness, "the Collection")
            page.set_viewport_size({"width": 1300, "height": 900})
        harness.step("(h) 390x844: the Preview fits with no sideways scroll", phone)

        # ---------- (i) the Look row on the unrigged Preview (T23) ----------
        def open_preview(name):
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(f".mesh-card:has-text('{name}')", timeout=30000)
            page.locator(f".mesh-card:has-text('{name}')").first.locator(".mesh-card-name").click()
            page.wait_for_selector(".preview3d-look .look-chip[data-lookpreset]", timeout=60000)

        def look_probe():
            return page.evaluate("() => Shell.lastPreview.lookProbe()")

        def click_look(selector, label):
            item = page.locator(f".preview3d-look {selector}").first
            assert item.is_visible(), f"the Look row shows {label}"
            item.click()
            page.wait_for_timeout(350)

        def look_unrigged():
            open_preview("teapot pot")
            base = look_probe()
            assert base["meshes"] > 0, f"the model is in the viewer: {base}"
            for key in ("studio", "soft", "sunset", "rim", "flat"):
                click_look(f".look-chip[data-lookpreset='{key}']", f"the {key} lighting preset")
            for key in ("grey", "white", "black", "gradient", "checker"):
                click_look(f".look-swatch[data-lookbg='{key}']", f"the {key} backdrop")
            for cls in ("look-grid", "look-shadow"):
                control = page.locator(f".preview3d-look .{cls}").first
                control.click()   # off
                control.click()   # back on
            # Each filter must still DRAW the model, not just swap materials: a one-item material list on a
            # single-material mesh draws nothing (2026-11-13: Clay/Wireframe/Normals showed an empty floor).
            # The canvas is transparent where nothing is drawn, so with grid and shadow off, the share of
            # opaque pixels is the model's.
            for cls in ("look-grid", "look-shadow"):
                page.locator(f".preview3d-look .{cls}").first.click()   # off for the pixel count
            def model_share():
                return page.evaluate("""async () => {
                    const url = Shell.lastPreview.snapshot();
                    const img = new Image(); img.src = url; await img.decode();
                    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
                    const g = c.getContext('2d'); g.drawImage(img, 0, 0);
                    const d = g.getImageData(0, 0, c.width, c.height).data; let n = 0;
                    for (let i = 3; i < d.length; i += 4) if (d[i] > 200) n++;
                    return n / (c.width * c.height); }""")
            drawn = model_share()
            assert drawn > 0.005, f"the model draws with its own materials: {drawn:.4f} of the canvas"
            for key in ("toon", "clay", "wireframe", "normals"):
                click_look(f".look-chip[data-lookfilter='{key}']", f"the {key} filter")
                share = model_share()
                # a wireframe draws only its edges (a few lines on the test's box), so it just has to draw something
                least = 0.0005 if key == "wireframe" else drawn * 0.5
                assert share > least, f"the {key} filter still draws the model: {share:.4f} vs {drawn:.4f}"
            for cls in ("look-grid", "look-shadow"):
                page.locator(f".preview3d-look .{cls}").first.click()   # back on
            shot(page, "look-normals-unrigged.png")
            click_look(".look-swatch[data-lookbg='black']", "black backdrop")
            click_look(".look-chip[data-lookpreset='sunset']", "Sunset preset")
            click_look(".look-chip[data-lookfilter='toon']", "Toon filter")
            tooned = look_probe()
            assert tooned["toon"] >= base["meshes"], f"the toon ramp is on every mesh: {tooned}"
            assert tooned["maps"] == base["maps"], f"toon keeps the base colour maps: {tooned} vs {base}"
            shot(page, "toon.png")
            click_look(".look-chip[data-lookfilter='clay']", "Clay filter")
            shot(page, "clay.png")
            click_look(".look-swatch[data-lookbg='white']", "white backdrop")
            click_look(".look-chip[data-lookpreset='rim']", "Rim preset")
            shot(page, "rim.png")
            click_look(".look-swatch[data-lookbg='black']", "black backdrop")
            click_look(".look-chip[data-lookpreset='sunset']", "Sunset preset")
            click_look(".look-chip[data-lookfilter='normal']", "Normal filter")
            shot(page, "sunset-black.png")
            back = look_probe()
            for key in ("meshes", "materials", "maps"):
                assert_eq(back[key], base[key], f"Default restores the model's own {key}")
            assert_eq(back["toon"], 0, "Normal leaves no toon material")
        harness.step("(i) the unrigged Preview: every preset, backdrop and filter applies; Normal restores",
                     look_unrigged)

        # ---------- (j) Snapshot files the view as an image made from the model ----------
        def snapshot_files_image():
            before = box.api("/api/assets?limit=200")["assets"]
            ids = {a["id"] for a in before}
            parent = page.evaluate("() => Shell.lastPreview.lookParent")
            page.locator(".preview3d-look .look-snapshot").first.click()
            page.wait_for_selector("#toast:has-text('Look saved')", timeout=40000)
            deadline = time.time() + 30
            made = []
            while time.time() < deadline:
                children = box.api(f"/api/assets?parent={parent}&limit=100")["assets"]
                made = [a for a in children if a["kind"] == "image" and a["id"] not in ids]
                if made:
                    break
                time.sleep(0.5)
            assert made, f"the Snapshot made an image asset under {parent}"
            asset = box.api(f"/api/assets/{made[0]['id']}")["asset"]
            assert asset["kind"] == "image", f"a snapshot is a picture: {asset['kind']}"
            assert parent in asset["parents"], f"the picture is made from the model: {asset['parents']}"
        harness.step("(j) Snapshot saves the view as an image asset, parented to the model", snapshot_files_image)

        # ---------- (k) the Look row on the rigged player, mid-animation ----------
        def look_rigged():
            # (g) drafted keeper's rig, so its current model is the unrigged one: rig it the way the
            # Rig step does (an autorig job), which is also what "Rig it" from the Preview starts.
            open_preview("keeper")
            page.locator(".mesh-preview-head button:has-text('Rig it')").click()
            page.wait_for_selector(".step.open .tile:has-text('Automatic')", timeout=90000)
            after = now_seconds(page)
            press(page, "Automatic")
            primary(page).click()
            # keeper's old rig is a draft, so the identical request is handed back as "Already done";
            # the toast's own answer queues a fresh run — that is how the Rig step repeats a rig.
            page.locator("#toast button:has-text('Run it again anyway')").click(timeout=15000)
            job_done_opening(box, "autorig", after)
            page.wait_for_selector(".step.open .animate-panel", timeout=120000)
            press(page, "Done")
            page.wait_for_selector(".mesh-preview .animate-panel .animate-clip", timeout=120000)
            page.wait_for_timeout(900)   # the player starts its first clip on load: the model is moving
            assert page.evaluate("() => !!Shell.lastPreview.animateTime && Shell.lastPreview.animateTime() !== null"), \
                "the clip is playing while the look changes"
            base = look_probe()
            assert base["meshes"] > 0 and base["maps"] > 0, f"the rigged model shows its textures: {base}"
            for key in ("studio", "soft", "sunset", "rim", "flat"):
                click_look(f".look-chip[data-lookpreset='{key}']", f"the {key} preset (rigged)")
            for key in ("grey", "white", "black", "gradient", "checker"):
                click_look(f".look-swatch[data-lookbg='{key}']", f"the {key} backdrop (rigged)")
            for cls in ("look-grid", "look-shadow"):
                control = page.locator(f".preview3d-look .{cls}").first
                control.click()
                control.click()
            click_look(".look-chip[data-lookfilter='toon']", "the Toon filter (rigged)")
            tooned = look_probe()
            assert tooned["toon"] >= base["meshes"], f"toon works on the skinned, animating mesh: {tooned}"
            assert tooned["maps"] == base["maps"], f"toon keeps the rigged model's maps: {tooned} vs {base}"
            for key in ("clay", "wireframe", "normals"):
                click_look(f".look-chip[data-lookfilter='{key}']", f"the {key} filter (rigged)")
            click_look(".look-chip[data-lookfilter='normal']", "Normal filter (rigged)")
            back = look_probe()
            for key in ("meshes", "materials", "maps"):
                assert_eq(back[key], base[key], f"Normal restores the rigged model's own {key}")
            page.locator(".preview3d-look .look-snapshot").first.click()
            page.wait_for_selector("#toast:has-text('Look saved')", timeout=40000)
        harness.step("(k) the rigged player: presets, backdrops, filters, and Snapshot on the playing model",
                     look_rigged)

        # ---------- (l) the look is remembered per viewer ----------
        def look_is_remembered():
            page.locator(".mesh-preview-head button:has-text('Close')").click()
            page.wait_for_selector(".stepper", state="visible", timeout=30000)
            page.locator(".mesh-card:has-text('teapot pot')").first.locator(".mesh-card-name").click()
            page.wait_for_selector(".preview3d-look .look-chip[data-lookpreset]", timeout=60000)
            page.wait_for_timeout(500)
            page.wait_for_selector(".look-chip[data-lookpreset='flat'][aria-pressed='true']", timeout=15000)
            page.wait_for_selector(".look-swatch[data-lookbg='checker'][aria-checked='true']", timeout=15000)
            page.wait_for_selector(".look-chip[data-lookfilter='normal'][aria-pressed='true']", timeout=15000)
            page.locator(".preview3d-look .look-chip[data-lookpreset='studio']").click()
            page.locator(".preview3d-look .look-swatch[data-lookbg='grey']").click()
            page.wait_for_selector(".look-chip[data-lookpreset='studio'][aria-pressed='true']", timeout=15000)
        harness.step("(l) the chosen look comes back per viewer from localStorage", look_is_remembered)

        # ---------- (m) a phone folds the Look row into one button ----------
        def phone_look():
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_selector(".preview3d-look .look-open", timeout=30000)
            assert page.locator(".preview3d-look .look-snapshot").first.is_visible() is False, \
                "on a phone the controls stay folded"
            no_side_ways(harness, "the folded Look row")
            page.locator(".preview3d-look .look-open").click()
            page.wait_for_selector(".preview3d-look.open .look-snapshot", state="visible", timeout=15000)
            no_side_ways(harness, "the opened Look row")
            page.set_viewport_size({"width": 1300, "height": 900})
        harness.step("(m) 390x844: the Look row folds to one button, opens in place, no sideways scroll",
                     phone_look)

        # ---------- (n) the model quality line (T24): step 3 and the Preview ----------
        def build_character(name, rig):
            """One humanoid from a picture, to the Model step — and, when asked, rigged, ending at Animate."""
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, f"{name}.png", support.png_bytes(640, 480, tone=120))
            page.wait_for_selector("text=One figure.", timeout=120000)
            press(page, "a character")
            press(page, "an A-pose")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill(name)
            after = now_seconds(page)
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=120000)
            if rig:
                press(page, "Next: Rig")
                press(page, "Automatic")
                primary(page).click()
                job_done_opening(box, "autorig", after)
                page.wait_for_selector(".step.open .animate-panel", timeout=120000)

        def open_qa(where):
            """Open the checks line in `where` and hand back its list."""
            page.locator(f"{where} .qa-badge summary").first.click()
            page.wait_for_selector(f"{where} .qa-badge[open]", timeout=15000)
            return page.locator(f"{where} .qa-badge").inner_text()

        def quality_line():
            build_character("vermilion fox", rig=False)
            page.wait_for_selector(".step.open .qa-badge summary", timeout=30000)
            line = page.locator(".step.open .qa-badge summary")
            assert_eq(line.inner_text(), "Checks ✓ 4/4", "the Model step counts the build checks")
            shot_qa(page, "checks-step3-closed.png")
            body = open_qa(".step.open")
            for label in ("whole", "no floaters", "normals", "pieces", "0 holes, 0 open edges",
                          "Fixed automatically: dropped 2 floating fragments (214 triangles)"):
                assert label in body, f"the checks list shows {label!r}: {body!r}"
            shot_qa(page, "checks-step3-open.png")
            page.locator(".step.open .qa-badge summary").first.click()   # closed again
            page.wait_for_selector(".step.open .qa-badge:not([open])", timeout=15000)
            # Rig it: the rig stage's own checks join the line (a rigged asset reads its model's report)
            after = now_seconds(page)
            press(page, "Next: Rig")
            press(page, "Automatic")
            primary(page).click()
            job_done_opening(box, "autorig", after)
            page.wait_for_selector(".step.open .animate-panel", timeout=120000)
            press(page, "Done")
            page.wait_for_selector(".mesh-preview:has-text('vermilion fox')", timeout=90000)
            page.wait_for_selector(".mesh-preview .animate-panel", timeout=120000)
            page.wait_for_selector(".mesh-preview-head .qa-badge summary", timeout=30000)
            head_line = page.locator(".mesh-preview-head .qa-badge summary")
            assert_eq(head_line.inner_text(), "Checks ✓ 7/7",
                      "the Preview line counts the rig checks as well")
            shot_qa(page, "checks-preview-closed.png")
            body = open_qa(".mesh-preview-head")
            for label in ("whole after rigging", "0 new holes, 0 pieces split off",
                          "facing the front", "turned +1.2 degrees", "feet level",
                          "Fixed automatically: added normals"):
                assert label in body, f"the rigged Preview lists {label!r}: {body!r}"
            shot_qa(page, "checks-preview-open.png")
            page.locator(".mesh-preview-head button:has-text('Close')").click()
            page.wait_for_selector(".stepper", state="visible", timeout=30000)
        harness.step("(n) the checks line: the Model step, the rigged Preview, and the list it opens",
                     quality_line)

        # ---------- (o) a run whose rig stage left warnings ----------
        def quality_warning():
            fake_qa(box, "warning")
            build_character("amber heron", rig=True)
            press(page, "Done")
            page.wait_for_selector(".mesh-preview:has-text('amber heron')", timeout=90000)
            page.wait_for_selector(".mesh-preview-head .qa-badge summary", timeout=30000)
            line = page.locator(".mesh-preview-head .qa-badge summary")
            assert_eq(line.inner_text(), "Checks ⚠ 2 warnings",
                      "soft failures after rigging read as warnings, never as a failure")
            shot_qa(page, "checks-warning-closed.png")
            body = open_qa(".mesh-preview-head")
            for label in ("⚠", "facing the front", "turned +13.5 degrees",
                          "feet level", "soles 1.20% of the height apart"):
                assert label in body, f"the warning list shows {label!r}: {body!r}"
            assert "✓" in body, "the checks that passed are listed with them"
            shot_qa(page, "checks-warning-open.png")
            page.locator(".mesh-preview-head button:has-text('Close')").click()
            page.wait_for_selector(".stepper", state="visible", timeout=30000)
            fake_qa(box, "full")
        harness.step("(o) a model the stage finished with warnings shows ⚠ and both details", quality_warning)

        # ---------- (p) a run with no report: no line, no error ----------
        def quality_absent():
            fake_qa(box, "none")
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, "kettle.png", support.png_bytes(640, 480, tone=180))
            page.wait_for_selector("text=One figure.", timeout=120000)
            press(page, "not a character")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("grey kettle")
            after = now_seconds(page)
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=120000)
            page.wait_for_timeout(1500)   # a report that was going to arrive has arrived
            assert_eq(page.locator(".qa-badge").count(), 0, "no report, no checks line")
            assert_eq(page.locator("#toast .message.error").count(), 0, "the page shows no error for it")
            shot_qa(page, "checks-none-step3.png")
            meshes = box.api("/api/assets?kind=mesh&limit=200")["assets"]
            newest = max(meshes, key=lambda a: float(a.get("created") or 0))
            answer = box.api(f"/api/assets/{newest['id']}/qa")
            assert_eq(answer["qa"], None, f"the API answers no report: {answer}")
            primary(page).click()   # Finish → the Preview
            page.wait_for_selector(".mesh-preview:has-text('grey kettle')", timeout=90000)
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=120000)
            assert_eq(page.locator(".mesh-preview-head .qa-badge").count(), 0, "the Preview shows no line either")
            assert_eq(page.locator("#toast .message.error").count(), 0, "no error on the page")
            shot_qa(page, "checks-none-preview.png")
            fake_qa(box, "full")
        harness.step("(p) a run with no report shows no line, on the step and in the Preview", quality_absent)

        harness.step("the Mesh page prints no null/undefined", lambda: harness.scan_no_null("the Mesh Preview page"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
