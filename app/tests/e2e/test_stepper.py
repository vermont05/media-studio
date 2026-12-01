#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the Mesh tab as a five-step stepper (T19, polished by T20, T21: detection never blocks)
against the fake turnaround app.

(a) a description all the way through: draw → read → answers → Make 3D → Rig (Automatic) → the Animate
    step, and a Collection card (name, kind badge, age); every step header carries its number circle,
    the jobs tray stays a collapsed pill while its jobs work inside their steps, the Model step is the
    viewer alone (no download/turn/wireframe/animation controls), step 1 asks for the .GLB's facing
    only after a .GLB has been picked, and the Animate step's clip lists are compact rows (the Mixamo
    library shows at least 8 rows at 1300x900, not four tall blocks);
(b) a sheet reads as Hunyuan MV, and a ¾ redraw reads as Pixal3D — the line and the fake run's engine;
    one primary button per step, and no option tile pressed before you press it;
(c) "not a character" finishes as a Static mesh; the "Rig anyway" override, the Place points marker
    editor, and the eight points that ride with the rig job;
(d) editing the Picture step marks the later steps out of date and keeps the old meshes in the strip;
(e) clicking a card's body opens the creation's Preview (no stepper), and Edit there opens the flow at
    its furthest step; a running job shows its progress inside its step when you leave and come back;
(f) 390x844: the page never scrolls sideways.
On a second box whose picture read takes 20 s (T21):
(g) nothing in the Picture step waits on the read: the kind answer, the character / A-pose answers, the
    redraw offers and the primary are all usable while "Autodetect: reading the picture…" runs, and
    Redraw starts its job before the read lands; the read fills only answers that are unset;
(h) answers you gave yourself stay after the read lands (the read found a sheet, you said one figure —
    your answer is the one that runs), and pressing Autodetect hands it back to the app;
(i) a failed read shows its own error with Retry in the step and nothing spins; Next: Make 3D works
    with your own answers, and Retry brings the read back.
Screenshots of steps 1/2/3/5 and the Collection at 1300x900 and 390x844 to /tmp/t21.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_stepper.py
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

SHOTS = Path("/tmp/t21")


def runs(box):
    with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
        data = json.loads(response.read())
    return data.get("runs", data) if isinstance(data, dict) else data


def newest_action(box, action, after=0):
    """The newest job with this action created after `after` — the stepper starts analyze/redraw jobs
    between the ones the test presses, so asking by action is how a test finds its own. The server's
    POST answers a moment after the click, so this waits a bit before it declares the job missing."""
    deadline = time.time() + 30
    while time.time() < deadline:
        jobs = box.api("/api/jobs?limit=80")["jobs"]
        mine = [j for j in jobs if j.get("action") == action and float(j.get("created") or 0) > after]
        if mine:
            return max(mine, key=lambda j: float(j.get("created") or 0))
        time.sleep(0.5)
    assert False, f"no job with action {action!r} after {after}"


def finish_job(box, job_id):
    job = box.wait_job(job_id, 240, want=("done", "failed", "cancelled"))
    assert_eq(job["status"], "done", f"job {job_id} ended {job['status']}: {job.get('error')}")
    return job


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


def wait_read(page, line, labels=False):
    """The autodetect line landing (T21). The per-figure view labels only exist for a sheet: one picture
    is the front, so nothing is asked about it."""
    page.wait_for_selector(f"text={line}", timeout=120000)
    if labels:
        page.wait_for_selector("select[title='This figure is']", timeout=30000)


def arm_analyze_fail(box, times=1, error="the app ran out of memory (test switch)"):
    """The fake app's switch: the next N picture reads the page asks for fail with this message
    (the studio's own read inside a job keeps working, so the job the user presses still runs)."""
    request = urllib.request.Request(f"http://127.0.0.1:{box.turnaround_port}/test/analyze-fail",
                                     data=json.dumps({"times": times, "error": error}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def visible_rows(page, selector):
    """Rows of a list whose whole box sits on screen: at 1300x900 the clip lists must read as rows."""
    page.wait_for_timeout(600)
    return page.evaluate("""(selector) => {
        const rows = [...document.querySelectorAll(selector)];
        return rows.filter((n) => {
            const b = n.getBoundingClientRect();
            return b.height > 0 && b.top >= 0 && b.bottom <= window.innerHeight;
        }).length;
    }""", selector)


def job_done_opening(box, action, after):
    """Wait for the job the stepper pressed: it finishes server-side, the derivation answers, the page redraws."""
    job = newest_action(box, action, after)
    finish_job(box, job["id"])
    return job


def shot(page, name):
    page.screenshot(path=str(SHOTS / name), full_page=True)


def no_side_ways(harness, where):
    """A phone is 390 px wide: the page may get taller, never wider."""
    page = harness.page
    page.wait_for_timeout(400)
    wide, room = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert_eq(wide <= room + 1, True, f"the page scrolls sideways at 390 px in {where}: {wide} px of content, {room} px of screen")


def detection_phases():
    """T21 on a box whose picture read takes 20 s: the Picture step answers, offers and works while it runs,
    the read fills only answers nobody gave, and a failed read says so with a Retry."""
    box = support.Box(analyze_delay=20).start()
    harness = support.Harness(box, "stepper-detect")
    try:
        page = harness.page
        page.set_viewport_size({"width": 1300, "height": 900})
        nav_mesh(harness)

        def answers_while_reading():
            upload_picture(harness, "slow-fox.png", support.png_bytes(640, 480, tone=70))
            page.wait_for_selector("text=Autodetect: reading the picture", timeout=30000)
            step = open_step(page)
            assert step.locator(".wiz-big img").is_visible(), "the picture is on screen while the read runs"
            assert step.locator(".spin").count() == 1, "the read shows as one quiet status line"
            for label in ("One figure", "A sheet of views", "A ¾ view", "Autodetect",
                          "a character", "not a character", "an A-pose", "no A-pose", "Make a ¾ view"):
                tile = step.get_by_role("button", name=label, exact=True)
                assert tile.is_visible() and not tile.is_disabled(), f"{label!r} is usable before the read lands"
            assert step.get_by_role("button", name="Autodetect", exact=True).get_attribute("aria-pressed") == "true", \
                "Autodetect is the picked answer while the read runs"
            assert primary(page).is_visible(), "the primary shows before the read lands"
            assert primary(page).is_disabled(), "it waits for the step's own answers, never for the read"
            assert "reading the picture" in step.inner_text()
        harness.step("(g) the whole Picture step works while the read runs", answers_while_reading)
        shot(page, "step2-reading-1300x900.png")

        after_redraw = float(page.evaluate("() => Date.now() / 1000")) - 1

        def redraw_before_the_read():
            press(page, "One figure")
            press(page, "a character")
            press(page, "no A-pose")
            assert open_step(page).get_by_role("button", name="Redraw in A-pose", exact=True).is_visible(), \
                "the A-pose redraw offer follows the answers, not the read"
            press(page, "Redraw in A-pose")
            press(page, "keep its angle")
            assert primary(page).inner_text() == "Redraw"
            assert not primary(page).is_disabled(), "Redraw is ready on the user's own answers, while the read runs"
            primary(page).click()
            page.wait_for_selector(".step.open .jstep", timeout=30000)
            row = box.api(f"/api/jobs/{newest_action(box, 'analyze', after_redraw)['id']}")["job"]
            assert row["status"] in ("queued", "running", "waiting"), \
                f"the redraw started while the read was still working: {row['status']}"
        harness.step("(g) Redraw in A-pose presses and runs before the read lands", redraw_before_the_read)
        harness.step("(g) the early redraw lands as a new version",
                     lambda: job_done_opening(box, "redraw", after_redraw))

        def fills_only_what_is_unset():
            wait_read(page, "One figure.")
            step = open_step(page)
            for label in ("no A-pose", "One figure", "a character"):
                assert step.get_by_role("button", name=label, exact=True).get_attribute("aria-pressed") == "true", \
                    f"the read fills only answers that were unset: {label!r} stays as you set it"
            assert step.get_by_role("button", name="Autodetect: one figure", exact=True).get_attribute("aria-pressed") == "false", \
                "your answer is the pressed one; the read's own tile only reports what it found"
            assert "Autodetect: one figure" in step.inner_text()
        harness.step("(g) the read fills only the answers nobody gave", fills_only_what_is_unset)
        shot(page, "step2-read-1300x900.png")

        def own_answer_wins():
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, "slow-sheet.png", support.png_bytes(1400, 900, tone=140))
            press(page, "One figure")
            press(page, "an A-pose")
            wait_read(page, "A sheet with 4 views.", labels=True)
            step = open_step(page)
            assert step.get_by_role("button", name="One figure", exact=True).get_attribute("aria-pressed") == "true", \
                "the read found a sheet; your answer stays the answer"
            assert step.get_by_role("button", name="A sheet of views", exact=True).get_attribute("aria-pressed") == "false"
            assert "your answer is used" in step.inner_text(), "the step says the read was overridden"
            assert "Pixal3D" in step.inner_text(), "the 3D method follows your answer"
        harness.step("(h) your own answer wins over the autodetect", own_answer_wins)
        shot(page, "step2-override-1300x900.png")

        def back_to_autodetect():
            press(page, "Autodetect: a sheet of views")
            page.wait_for_selector("text=Autodetect: reading the picture", timeout=30000)
            wait_read(page, "A sheet with 4 views.", labels=True)
            step = open_step(page)
            assert step.get_by_role("button", name="Autodetect: a sheet of views", exact=True).get_attribute("aria-pressed") == "true", \
                "with no answer of yours, the read's guess is the answer, shown on its own tile"
            assert step.get_by_role("button", name="A sheet of views", exact=True).get_attribute("aria-pressed") == "false", \
                "the guess is flipped by pressing a kind tile, not by pre-pressing one"
            assert "Hunyuan MV" in step.inner_text(), "and the 3D method follows it"
        harness.step("(h) pressing Autodetect hands the answer back to the app", back_to_autodetect)

        def failed_read_shows_and_retries():
            arm_analyze_fail(box, times=1)
            page.locator("button:has-text('+ New')").click()
            upload_picture(harness, "memory-fox.png", support.png_bytes(640, 480, tone=210))
            page.wait_for_selector("text=the app ran out of memory (test switch)", timeout=90000)
            step = open_step(page)
            assert step.get_by_role("button", name="Retry", exact=True).is_visible(), "the failed read shows Retry in the step"
            assert step.locator(".spin").count() == 0, "nothing spins on a failed read"
            assert step.locator(".wiz-big img").is_visible(), "the step still works with your own answers"
            for label in ("One figure", "A sheet of views", "A ¾ view", "a character", "an A-pose", "Make a ¾ view"):
                assert step.get_by_role("button", name=label, exact=True).is_visible(), f"{label!r} is there"
        harness.step("(i) a failed read shows its error and Retry, and nothing spins", failed_read_shows_and_retries)
        shot(page, "step2-failed-1300x900.png")

        def next_without_the_read():
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            press(page, "One figure")
            press(page, "a character")
            press(page, "an A-pose")
            assert not primary(page).is_disabled(), "Next: Make 3D is ready on your own answers, with the read failed"
            primary(page).click()
            page.wait_for_selector(".step.open .jstep", timeout=30000)
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=180000)
        harness.step("(i) Next: Make 3D works with the read failed (the job reads the picture itself)",
                     next_without_the_read)

        def retry_brings_it_back():
            page.locator("button:has-text('+ New')").click()
            arm_analyze_fail(box, times=1)
            upload_picture(harness, "retry-fox.png", support.png_bytes(640, 480, tone=120))
            page.wait_for_selector("text=the app ran out of memory (test switch)", timeout=90000)
            press(page, "Retry")
            wait_read(page, "One figure.")
            assert "Autodetect: one figure" in open_step(page).inner_text(), "Retry reads the picture again"
        harness.step("(i) Retry reads the picture again", retry_brings_it_back)

        harness.step("the Picture step prints no null/undefined", lambda: harness.scan_no_null("the Picture step"))
        return harness.finish()
    finally:
        box.stop()


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    box = support.Box().start()
    harness = support.Harness(box, "stepper")
    page = None
    created = []          # job ids seen, so each step can ask for the one after it
    last_sheet_run = None  # creation (b)'s ¾ build run, named by its run name ('sheet fox')
    try:
        page = harness.page
        page.set_viewport_size({"width": 1300, "height": 900})
        nav_mesh(harness)

        # ---------- (a) a description, all five steps, to a "Rigged character" card ----------
        def start_asked():
            head = page.locator(".step.open .step-head").inner_text()
            assert "Start" in head, f"the open step is not Start: {head}"
            greyed = page.locator(".step.todo:not(.open) .step-summary").all_inner_texts()
            assert len(greyed) == 4, f"the four later steps are greyed one-liners: {greyed}"
            assert greyed[0].startswith("Read the picture"), f"step 2's greyed line: {greyed}"
            for label in ("one front picture", "a ¾ view", "a turnaround sheet"):
                assert page.locator(f"select option:has-text('{label}')").count() > 0, f"step 1 must offer {label!r}"
            assert page.get_by_role("button", name="Recent inputs").is_visible()
            assert page.get_by_role("button", name="Have a .GLB?").is_visible(), "the GLB entry is one quiet link"
            assert page.locator("select[title='It is facing']").count() == 0, \
                "the facing select appears only after a .GLB has been chosen"
            assert page.locator(".mesh-drop").is_visible(), "step 1 has the one upload/drop/paste row"
            assert primary(page).is_disabled(), "the primary starts disabled: the step has nothing it needs yet"
            assert page.locator(".step.open .step-actions button.primary").count() == 1, "one primary button"
            # T20: every step row carries its number in a circle (1 open, 2..5 greyed) — no lone spinners.
            nums = page.locator(".step-head .step-num").all_inner_texts()
            assert_eq(nums, ["1", "2", "3", "4", "5"], "every step header shows its number")
            assert page.locator(".step-head .spin").count() == 0, "no lone spinner in a header"
        harness.step("(a) Start asks, greys the future, and its primary starts disabled", start_asked)
        shot(page, "step1-start-1300x900.png")

        def glb_reveals_facing():
            page.locator("input.mesh-upload").set_input_files(
                {"name": "fox.glb", "mimeType": "model/gltf-binary", "buffer": b"glTF\x02\x00\x00\x00"})
            page.wait_for_selector("select[title='It is facing']", timeout=10000)
            assert page.get_by_role("button", name="Use it").is_visible(), \
                "a picked .GLB shows the facing row, uploaded by its own quiet link"
            page.locator("button:has-text('+ New')").click()   # drop the pick; (a) continues from the description
            assert page.locator("select[title='It is facing']").count() == 0, "back to no facing select"
        harness.step("(a) step 1 asks for the .GLB's facing only after a .GLB is picked", glb_reveals_facing)

        def draw_it():
            page.locator("textarea[placeholder*='cartographer']").fill("a fox pilot with a brass scarf")
            page.wait_for_function("() => !document.querySelector('.step.open .step-actions button.primary').disabled",
                                   timeout=10000)
            primary(page).click()
            page.wait_for_selector(".step.open .step-actions", state="detached", timeout=30000)  # the working body replaces it
            page.wait_for_selector(".jstep", timeout=30000)
            page.wait_for_selector("button:has-text('Cancel')", timeout=20000)
            # T20: the job lives inside its step — the tray stays a collapsed pill and never covers the page.
            page.wait_for_selector("#jobs-tray.pill", timeout=10000)
            assert page.locator("#jobs-tray.pill").count() == 1, "the jobs tray is a collapsed pill on the Mesh tab"
            assert_eq(page.evaluate("() => document.body.classList.contains('tray-open')"), False,
                      "an open tray must not cover the step the user is working in")
            pill = page.locator("#jobs-tray.pill").bounding_box()
            assert pill["width"] < 300 and pill["height"] < 120, f"the pill is small: {pill}"
        harness.step("(a) Next: draw the picture — the job works inside the Picture step, the tray stays a pill", draw_it)
        after = float(page.evaluate("() => Date.now() / 1000"))
        harness.step("(a) the drawing lands and the Picture step opens reading it",
                     lambda: job_done_opening(box, "generate", after - 1))
        page.wait_for_selector("text=One figure.", timeout=60000)   # the analysis, asked on entry
        page.wait_for_selector(".step.open .wiz-big img", timeout=40000)
        shot(page, "step2-picture-1300x900.png")

        def answers_a():
            # T21: nothing of yours is pre-selected. Step 1 drew a front picture, so the only answer that is
            # already in is that kind ("a known kind is pre-set; the analysis only fills the view labels").
            pressed = page.locator(".tile[aria-pressed='true']").all_inner_texts()
            assert pressed == ["One figure"], f"only the kind step 1 drew is pre-set: {pressed}"
            press(page, "a character")
            press(page, "an A-pose")
            line = page.locator(".step.open:has-text('Next: Make 3D')").inner_text()
            assert "Pixal3D" in line, f"one picture names Pixal3D: {line[-200:]!r}"
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("fox pilot")   # the creation's name (e) opens by
        harness.step("(a) the answers, with no tile pressed before you press one", answers_a)

        def make_it():
            press(page, "Next: Make 3D")
            page.wait_for_selector(".step.open:has-text('Model')", timeout=30000)
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("(a) Next: Make 3D opens the Model step working", make_it)
        job_make = job_done_opening(box, "from_sheet", after - 1)
        page.wait_for_selector(".step.open .viewer3d canvas", timeout=90000)
        shot(page, "step3-model-1300x900.png")

        def model_answers():
            check = page.locator(".mesh-check").inner_text()
            assert "a character (from the picture)" in check, f"the humanoid answer from step 2 carries onto the mesh: {check}"
            assert page.get_by_role("button", name="Not a character").is_visible(), "the check can be overridden"
            assert page.get_by_role("button", name="Finish without rigging").is_visible()
            assert page.get_by_role("button", name="Back to picture").is_visible()
            assert not primary(page).is_disabled(), "Next: Rig is ready the moment the mesh is"
            # T20: the Model step is the viewer alone — no downloads, no Turn buttons, no Reset view,
            # no Wireframe, no Animation picker/Play, no Place rig markers (those are step 5's Export).
            step = open_step(page)
            for label in ("Reset view", "Wireframe", "Play"):
                assert step.get_by_role("button", name=label, exact=True).count() == 0, f"{label} is gone from step 3"
            for label in ("Download", "OBJ", "Place rig markers", "Turn"):
                assert step.locator(f"a:has-text('{label}')").count() == 0, f"{label} is gone from step 3"
            assert step.locator("select[title='Animation']").count() == 0, "no animation picker in step 3"
            assert "Download" not in step.locator(".viewer3d").inner_text(), "the viewer is the model alone"
        harness.step("(a) Model shows the viewer, the carried humanoid answer, and the secondaries", model_answers)

        def rig_it():
            # Rigging is optional (2026-11-13, DESIGN.md): a model lands unrigged, so the Rig step opens
            # with its two modes and the primary waits for the pick.
            press(page, "Next: Rig")
            page.wait_for_selector(".step.open .tile:has-text('Automatic')", timeout=60000)
            rig = page.locator(".step.open").inner_text()
            assert "Automatic" in rig and "Place points" in rig, f"the Rig step opens with its modes: {rig[:160]!r}"
            assert page.locator(".tile[aria-pressed='true']").count() == 0, "the Rig tiles start unpressed"
            assert primary(page).is_disabled(), "Next: Rig & animate waits for the rig mode"
            press(page, "Automatic")
            shot(page, "step4-rig-1300x900.png")
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            primary(page).click()
            job_done_opening(box, "autorig", after)
            page.wait_for_selector(".step.open .animate-panel", timeout=90000)
        harness.step("(a) Next: Rig opens the rig modes; Automatic rigs it and opens the player", rig_it)
        shot(page, "step5-animate-1300x900.png")

        def finish_a():
            # T21: one compact row per clip. The clip list fills its box, and its auto rows used to stretch
            # to it: four clips became four 126 px blocks, and only four of them fitted at 1300x900.
            # the rows appear when the rigged file's own clips are parsed, a moment after the panel mounts
            page.wait_for_selector(".animate-clip-list .animate-clip", timeout=60000)
            assert page.locator(".animate-clip-list .animate-clip").count() > 0, "the clip list is searchable by name"
            tall = page.evaluate("() => [...document.querySelectorAll('.animate-clip-list .animate-clip')]"
                                 ".map((n) => Math.round(n.getBoundingClientRect().height))")
            assert tall and all(h < 44 for h in tall), f"each clip is one compact row: {tall}"
            page.get_by_role("tab", name="Mixamo library").click()
            page.wait_for_selector(".animate-lib-row", timeout=60000)
            page.locator(".animate-lib-list").scroll_into_view_if_needed()
            rows = visible_rows(page, ".animate-lib-row")
            assert rows >= 8, f"the library shows at least 8 compact clip rows at 1300x900: {rows}"
            shot(page, "step5-clips-1300x900.png")
            page.get_by_role("tab", name="Clips").click()
            page.set_viewport_size({"width": 1600, "height": 1400})   # room for scroll clicks: see memory
            page.wait_for_timeout(400)
            assert page.get_by_text("Show bones").first.is_visible(), "the player carries Show bones"
            assert "Download the rigged model" in page.locator(".step.open").inner_text()
            press(page, "Done")
            # T22: Done lands on the creation's Preview — the player, in place of the stepper, on its own hash.
            page.wait_for_selector(".mesh-preview:has-text('fox pilot')", timeout=60000)
            page.wait_for_selector(".mesh-preview .animate-clip-list .animate-clip", timeout=60000)
            assert "/preview/" in page.url, f"the Preview has its own hash: {page.url}"
            head = page.locator(".mesh-preview-head").inner_text()
            for label in ("Rigged character", "old", "Edit", "Close"):
                assert label in head, f"the Preview header shows {label!r}: {head[:200]!r}"
            assert page.locator(".mesh-preview-head button.primary").inner_text() == "Edit", "Edit is the primary-looking action"
            page.wait_for_selector(".mesh-card:has-text('Rigged character')", timeout=30000)
            card = page.locator(".mesh-card").first.inner_text()
            # T20: the card shows thumbnail, name, kind badge, age (+N versions) — not the engine line,
            # not the repeated "Rigged & animated" line, not an Open link, not a separate ▶ Animate link.
            assert "Rigged character" in card and "old" in card and "fox pilot" in card, f"the card line: {card[:200]!r}"
            assert "Rigged & animated" not in card, f"the stop line is not repeated on the card: {card[:200]!r}"
            assert "Pixal3D" not in card, f"the engine line is not on the card: {card[:200]!r}"
            assert page.locator(".mesh-card button:has-text('Open')").count() == 0, "no Open link — the whole card opens"
            assert page.locator(".mesh-card button:has-text('▶ Animate')").count() == 0, "no separate Animate link"
            assert not page.locator(".stepper").first.is_visible(), "the Preview stands in the stepper's page area"
            page.locator(".mesh-preview-head button:has-text('Close')").click()   # back to the collection
            page.wait_for_selector(".stepper", state="visible", timeout=30000)
            assert page.locator(".mesh-card").count() >= 1, "Close returns to the Collection"
        harness.step("(a) the player, Done → the Preview, and a Rigged character card in the Collection", finish_a)
        page.set_viewport_size({"width": 1300, "height": 900})
        page.locator("button:has-text('+ New')").click()
        page.wait_for_selector(".mesh-card", timeout=30000)
        page.evaluate("() => { const w = document.querySelector('#workspace'); w.scrollTo(0, w.scrollHeight); }")
        page.wait_for_timeout(400)
        shot(page, "collection-1300x900.png")

        # ---------- (b) a sheet reads Hunyuan MV; a ¾ redraw reads Pixal3D; one primary, none pressed ----------
        nav_mesh(harness)
        page.locator("button:has-text('+ New')").click()
        upload_picture(harness, "four-fox.png", support.png_bytes(1400, 900, tone=140))
        wait_read(page, "A sheet with 4 views.", labels=True)

        def sheet_line():
            press(page, "a character")
            press(page, "an A-pose")
            open_step(page).locator(".mesh-more summary").click()
            open_step(page).locator("input[placeholder*='character']").fill("sheet fox")
            text = open_step(page).inner_text()
            assert "Hunyuan MV" in text, f"a sheet names the multi-view renderer: {text[-200:]!r}"
            assert page.locator(".step.open .step-actions button.primary").count() == 1, "one primary button on the step"
            assert page.locator(".step.open:has-text('Next: Make 3D')").is_visible()
        harness.step("(b) a sheet's engine line is Hunyuan MV; the step has one primary", sheet_line)

        def quarter_flow():
            nonlocal last_sheet_run
            press(page, "Make a ¾ view")
            assert page.locator(".tile[aria-pressed='true']:has-text('Make a ¾ view')").count() == 1
            assert primary(page).inner_text() == "Redraw", "picking an offer turns the primary into Redraw"
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            primary(page).click()
            job_done_opening(box, "redraw", after)
            page.wait_for_selector("text=One figure.", timeout=60000)
            line = open_step(page).inner_text()
            assert "Pixal3D" in line, f"the ¾ picture names Pixal3D: {line[-200:]!r}"
            assert "¾ view" in line, "the step says the picture is a ¾ view"
            before = {r.get("name") for r in runs(box)}
            after2 = float(page.evaluate("() => Date.now() / 1000")) - 1
            press(page, "Next: Make 3D")
            job = job_done_opening(box, "from_sheet", after2)
            made = [r for r in runs(box) if r.get("name") not in before]
            assert made, "the ¾ build made no run on the app"
            run = made[0]
            last_sheet_run = run.get("name")
            assert_eq(run.get("layout"), "view", "the ¾ picture runs in its own perspective")
            assert_eq(run.get("engine"), "pixal3d", "a ¾ picture runs on the single-picture engine")
            assert_eq(float(run.get("view_yaw")), 40.0, "at the angle the redraw drew")
            assert_eq(job["params"].get("pose"), "drawn", "the ¾ picture is modelled as drawn")
        harness.step("(b) Make a ¾ view → Redraw → Pixal3D, and the run agrees", quarter_flow)

        # ---------- (c) "not a character" finishes static; Rig anyway + Place points sends the eight ----------
        page.locator("button:has-text('+ New')").click()
        upload_picture(harness, "teapot.png", support.png_bytes(640, 480, tone=200))
        wait_read(page, "One figure.")
        after_c = float(page.evaluate("() => Date.now() / 1000")) - 1

        def not_a_character():
            press(page, "not a character")
            assert page.locator(".tile[aria-pressed='true']:has-text('not a character')").count() == 1
            assert page.locator(".step.open:has-text('Make a ¾ view')").is_visible(), \
                "the offers step only asks what a character needs"
            press(page, "Next: Make 3D")
            job_done_opening(box, "from_sheet", after_c)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=90000)
            check = page.locator(".mesh-check").inner_text()
            assert "not a character" in check, check
            assert primary(page).inner_text() == "Finish", "the primary is Finish when it is not a character"
            assert page.get_by_role("button", name="Rig anyway").is_visible(), "…with an override beside it"
        harness.step("(c) not a character → Finish as the primary, with the Rig-anyway override", not_a_character)
        shot(page, "step3-static-1300x900.png")

        def marker_flow():
            press(page, "Rig anyway")
            press(page, "Next: Rig")
            press(page, "Place points (Mixamo style)")
            canvas = page.locator(".marker-canvas")
            canvas.wait_for(timeout=30000)
            # The pins ride the front view: drag only after the app's geometry lands (the note says so,
            # and the step rebuilds from the cache — the canvas you are about to grab is the live one).
            page.wait_for_selector(".step.open:has-text('Drag the eight points onto the model')", timeout=30000)
            box2 = canvas.bounding_box()
            page.mouse.move(box2["x"] + 160, box2["y"] + 35)      # the suggested chin pin (front-view geometry)
            page.mouse.down()
            page.mouse.move(box2["x"] + 172, box2["y"] + 41, steps=4)
            page.mouse.up()
            shot(page, "step4-markers-1300x900.png")
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            primary(page).click()
            page.wait_for_selector(".step.open:has-text('Animate') .jstep", timeout=30000)
            job = job_done_opening(box, "rig_markers", after)
            markers = job["params"]["markers"]
            assert_eq(sorted(markers.keys()), sorted(["chin", "groin", "LeftElbow", "RightElbow",
                                                      "LeftWrist", "RightWrist", "LeftKnee", "RightKnee"]),
                      "the rig request carries all eight points")
            assert abs(markers["chin"][0] - 0.0) > 0.01, f"the dragged chin rides with the request: {markers['chin']}"
            page.wait_for_selector(".step.open .animate-panel", timeout=90000)
        harness.step("(c) Rig anyway → Place points: drag a pin, and the eight points ride with the rig job", marker_flow)

        # ---------- (d) editing the Picture marks the later steps out of date, old meshes stay in the strip ----------
        def try_again_makes_two():
            # back on creation (b): its Model step behind the ¾ mesh — press Try again for a second version
            page.locator("button:has-text('+ New')").click()
            cards = page.locator(".mesh-card")
            assert cards.count() >= 2, "the collection shows the creations made so far"
            card_b = page.locator(".mesh-card:has-text('sheet fox')").first
            card_b.locator(".mesh-card-name").click()   # T22: the whole card opens the Preview
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=60000)
            page.locator(".mesh-preview-head button:has-text('Edit')").click()   # …and the flow opens from Edit
            page.wait_for_selector(".step-head:has-text('Model') button:has-text('Edit')", timeout=60000)
            page.locator(".step-head:has-text('Model') button:has-text('Edit')").click()
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=60000)
            assert page.get_by_role("button", name="Try again").is_visible(), "a character's Model step offers Try again"
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            press(page, "Try again")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".mesh-versions .thumb", timeout=30000)
            assert page.locator(".mesh-versions .thumb").count() >= 2, "both model versions are in the strip"
            # (Try again keeps both models as versions inside the step; the +N versions chip shows on
            #  cards whose older files were tucked away as drafts — the drafts suite covers that.)
        harness.step("(d) Try again keeps both model versions in the strip", try_again_makes_two)

        def edit_marks_out_of_date():
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            page.locator(".step-head:has-text('Picture') button:has-text('Edit')").click()
            page.wait_for_selector(".step.open:has-text('Picture')", timeout=20000)
            press(page, "Make a ¾ view")
            primary(page).click()
            job_done_opening(box, "redraw", after)
            page.wait_for_selector("text=One figure.", timeout=60000)
            # The out-of-date line is derived: it lands with the group's derivation refresh. Rigging is
            # optional (2026-11-13): this creation never rigged, so Rig and Animate are plain todo and
            # the Model step — its mesh, kept, predates the new picture — is the one that reads out of date.
            page.wait_for_selector(".step.out", timeout=90000)
            assert "out of date" in page.locator(".step-head:has-text('Model')").inner_text(), \
                "the model made from the old picture reads out of date"
            assert page.locator(".step-head:has-text('Model') button:has-text('Edit')").count() == 1, \
                "an out-of-date step collapses to a line with Edit — its work is kept, not deleted"
            assert page.locator(".step.todo:has-text('Rig')").count() == 1, \
                "the untouched Rig step is a greyed line, not out of date"
        harness.step("(d) editing the Picture marks the made steps out of date (kept, with Edit)", edit_marks_out_of_date)

        # ---------- (e) a card opens the Preview (Edit → the flow); a running job shows progress when you leave and return ----------
        def reopen_preview_and_edit():
            page.locator("button:has-text('+ New')").click()
            rig_card = page.locator(".mesh-card:has-text('fox pilot')").first
            rig_card.locator(".mesh-card-name").click()   # T22: the card body opens the Preview, not the flow
            page.wait_for_selector(".mesh-preview .viewer3d canvas, .mesh-preview .animate-panel", timeout=60000)
            assert not page.locator(".stepper").first.is_visible(), "no stepper while the Preview is open"
            assert "/preview/" in page.url, f"the Preview rides its own hash: {page.url}"
            # fox pilot was rigged at (a): its current model is the rigged one, so the Preview is the
            # player and the furthest step is Animate.
            head = page.locator(".mesh-preview-head").inner_text()
            assert "fox pilot" in head and "old" in head and "Edit" in head, f"the Preview header: {head[:200]!r}"
            shot(page, "preview-card-1300x900.png")
            page.locator(".mesh-preview-head button:has-text('Edit')").click()
            page.wait_for_selector(".step.open .animate-panel", timeout=90000)
            head = page.locator(".step.open .step-head").inner_text()
            assert "Animate" in head, f"Edit opens the flow at the furthest step: {head}"
        harness.step("(e) a card opens the Preview; Edit opens the flow at the furthest step", reopen_preview_and_edit)

        def running_shows_inside():
            # "Try again" on (a)'s untouched creation makes a model run (~15 s here): time to leave and come back.
            page.locator("button:has-text('+ New')").click()
            card = page.locator(".mesh-card:has-text('fox pilot')").first
            card.locator(".mesh-card-name").click()
            page.wait_for_selector(".mesh-preview .viewer3d canvas, .mesh-preview .animate-panel", timeout=60000)
            page.locator(".mesh-preview-head button:has-text('Edit')").click()
            page.wait_for_selector(".step-head:has-text('Model') button:has-text('Edit')", timeout=60000)
            page.locator(".step-head:has-text('Model') button:has-text('Edit')").click()
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=60000)
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            press(page, "Try again")
            page.wait_for_selector(".step.open .jstep", timeout=30000)
            harness.goto("#library")                          # leave while it works
            harness.goto("#m/mesh")
            card = page.locator(".mesh-card:has-text('fox pilot')").first
            card.locator(".mesh-card-name").click()
            page.wait_for_selector(".mesh-preview", state="visible", timeout=60000)
            page.locator(".mesh-preview-head button:has-text('Edit')").click()
            page.wait_for_selector(".step.working .jstep", timeout=60000)
            assert page.locator("#jobs-tray.pill").count() == 1, "the tray stays a pill while the job works in its step"
            working = page.locator(".step.open").inner_text()
            assert "working" in working.lower() or "running" in working.lower(), f"the job shows inside its step: {working[:200]!r}"
            assert page.locator(".step.open button:has-text('Cancel')").is_visible(), "Cancel rides along"
            job_done_opening(box, "from_sheet", after)
        harness.step("(e) leaving and returning shows the job still running inside its step", running_shows_inside)

        # ---------- (f) a phone ----------
        def phone():
            page.set_viewport_size({"width": 390, "height": 844})
            nav_mesh(harness)
            no_side_ways(harness, "step 1")
            shot(page, "step1-start-390x844.png")
            upload_picture(harness, "phone-fox.png", support.png_bytes(1400, 900, tone=90))
            wait_read(page, "A sheet with 4 views.", labels=True)
            no_side_ways(harness, "step 2")
            shot(page, "step2-picture-390x844.png")
            press(page, "a character")
            press(page, "an A-pose")
            after = float(page.evaluate("() => Date.now() / 1000")) - 1
            press(page, "Next: Make 3D")
            page.wait_for_selector(".step.open .jstep", timeout=30000)
            no_side_ways(harness, "the working Model step")
            job_done_opening(box, "from_sheet", after)
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=90000)
            no_side_ways(harness, "the Model step with its 3D view")
            shot(page, "step3-model-390x844.png")
            press(page, "Next: Rig")
            press(page, "Automatic")
            primary(page).click()
            page.wait_for_selector(".step.open .animate-panel", timeout=120000)
            no_side_ways(harness, "the Animate step")
            shot(page, "step5-animate-390x844.png")
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card", timeout=30000)
            page.evaluate("() => { const w = document.querySelector('#workspace'); w.scrollTo(0, w.scrollHeight); }")
            page.wait_for_timeout(400)
            shot(page, "collection-390x844.png")
            no_side_ways(harness, "the Collection")
            page.set_viewport_size({"width": 1300, "height": 900})
        harness.step("(f) 390x844: steps, viewer and collection fit with no sideways scroll", phone)

        harness.step("the Mesh page prints no null/undefined", lambda: harness.scan_no_null("the Mesh stepper"))
        harness.close()                 # the detect phases open their own box: the Playwright slot must be free
        detect_code = detection_phases()      # T21: its own box, with a 20 s picture read

        code = harness.finish()
        return 0 if (code == 0 and detect_code == 0) else 1
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
