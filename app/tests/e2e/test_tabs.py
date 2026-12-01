#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for the top tab bar (T18): Chat | Library | Voice | Music | Image | Video | Swap | Mesh.

At 1300x900 the tab row reads exactly that order, the workspace starts at the left edge (no 212 px column),
every tab opens its panel, #m/characters and #m/objects land on Mesh, #m/demo and #scenes keep working.
At 390x844 the page never scrolls sideways, the tab row scrolls on its own, and every tab is reachable.
On Mesh: the wizard makes a model, the advanced Objects photo → 3D form queues a job, and one Results
list shows meshes from both modules. Screenshots to /tmp/t18.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_tabs.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

SHOTS = Path("/tmp/t18")
TABS = ["Chat", "Library", "Voice", "Music", "Image", "Video", "Swap", "Mesh"]


def tab_labels(page):
    return [link.inner_text().strip() for link in page.locator("#nav-modules .nav-link").all()]


def no_side_ways(harness, where):
    """A phone is 390 px wide: the page may get taller, never wider."""
    page = harness.page
    page.wait_for_timeout(400)
    wide, room = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
    assert_eq(wide <= room + 1, True, f"the page scrolls sideways at 390 px in {where}: {wide} px of content, {room} px of screen")


def shot(page, name):
    page.screenshot(path=str(SHOTS / name), full_page=True)


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    box = support.Box().start()
    harness = support.Harness(box, "tabs")
    try:
        page = harness.page
        page.set_viewport_size({"width": 1300, "height": 900})
        harness.goto()

        # ---------- (a) the tab row, at 1300x900 ----------
        def bar_order():
            labels = tab_labels(page)
            assert_eq(labels, TABS, "the tab row")
            nav = page.locator("#nav").bounding_box()
            assert nav["height"] <= 60, f"the bar is {nav['height']} px tall (EM680's is 44)"
            work = page.locator("#workspace").bounding_box()
            assert work["x"] <= 1, f"the workspace starts at x={work['x']} (the left column is not gone)"
            assert work["y"] >= nav["height"] - 1, "the workspace is not under the bar"
            name = page.locator("#box-name").inner_text().strip()   # the shell prints the box's own name here
            assert name, "the bar shows no title"
        harness.step("1300x900: tabs read Chat, Library, Voice, Music, Image, Video, Swap, Mesh; no left column", bar_order)

        def each_tab_opens():
            for label in TABS:
                page.locator(f"#nav-modules .nav-link:has-text('{label}')").click()
                # The new panel's heading, then the tab's own mark: both land only after the render finishes.
                if label == "Library":
                    page.wait_for_selector(".lib-bar", timeout=30000)
                else:
                    page.wait_for_selector(f"#workspace h2:has-text('{label}')", timeout=30000)
                if label == "Mesh":
                    page.wait_for_selector(".stepper .step, .mesh-grid", timeout=20000)
                page.wait_for_selector(f"#nav-modules .nav-link[aria-current='page']:has-text('{label}')",
                                       timeout=20000)
        harness.step("1300x900: every tab opens its panel and marks itself current", each_tab_opens)

        def old_links_and_routes():
            harness.goto("#m/characters")
            page.wait_for_selector(".stepper .step", timeout=20000)
            assert "Mesh" in page.locator("#workspace h2").inner_text(), "#m/characters did not land on Mesh"
            harness.goto("#m/objects")
            page.wait_for_selector(".host-advanced", timeout=20000)
            assert "Mesh" in page.locator("#workspace h2").inner_text(), "#m/objects did not land on Mesh"
            harness.goto("#scenes")
            page.wait_for_selector("button:has-text('+ New scene')", timeout=20000)
            assert "Scenes" not in tab_labels(page), "Scenes got a tab"
            harness.goto("#m/demo")
            page.wait_for_selector("#workspace h2:has-text('Demo')", timeout=20000)
            assert "Demo" not in tab_labels(page), "Demo got a tab"
        harness.step("#m/characters and #m/objects open Mesh; #scenes and #m/demo keep working with no tabs", old_links_and_routes)

        # ---------- (b) Mesh: wizard + advanced Objects form + one merged Results ----------
        def stepper_makes_a_model():
            harness.goto("#m/mesh")
            page.wait_for_selector(".stepper .step", timeout=30000)
            page.locator(".mesh-drop input.mesh-picture-input").set_input_files(
                {"name": "tab-fox.png", "mimeType": "image/png", "buffer": support.png_bytes(640, 480, tone=60)})
            page.wait_for_selector("text=One figure.", timeout=60000)
            page.locator(".step.open").get_by_role("button", name="a character", exact=True).click()
            page.locator(".step.open").get_by_role("button", name="an A-pose", exact=True).click()
            page.locator(".step.open .mesh-more summary").click()   # the name lives under "More options"
            page.locator(".step.open input[placeholder*='character']").fill("tab fox")
            page.locator(".step.open").get_by_role("button", name="Next: Make 3D").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("Mesh: the stepper makes a model", stepper_makes_a_model)
        job_wiz = box.wait_job(box.newest_job(), 240, want=("done", "failed"))
        harness.step("Mesh: the stepper's run finishes",
                     lambda: assert_eq(job_wiz["status"], "done", f"the run ended {job_wiz['status']}: {job_wiz.get('error')}"))

        def objects_form_queues_a_job():
            summary = page.locator("summary:has-text('All options (advanced)')")
            summary.click()
            page.wait_for_selector("select[title='3D method']:visible", timeout=20000)   # the Characters form
            page.wait_for_selector("button:has-text('One photo'):visible", timeout=20000)  # and the Objects forms
            adv = page.locator(".host-advanced").inner_text()
            assert "Characters — the whole Generate form" in adv, "the advanced box must head the Characters form"
            assert "Objects — photo → 3D" in adv, "the advanced box must head the Objects forms"
            page.locator("button:has-text('Pick photo')").click()
            harness.pick_modal_pick("image", 0)
            harness.submit("Make 3D").click()
            # The wizard's own finished job box also has steps; only the Objects one is on screen.
            page.wait_for_selector(".jstep:visible", timeout=30000)
        harness.step("Mesh: the advanced Objects photo → 3D form submits a job", objects_form_queues_a_job)
        job_obj = box.wait_job(box.newest_job(job_wiz["id"]), 240, want=("done", "failed"))
        harness.step("Mesh: the Objects job finishes",
                     lambda: assert_eq(job_obj["status"], "done", f"the job ended {job_obj['status']}: {job_obj.get('error')}"))

        def merged_results():
            # Under the full-gate load the card's first render can beat the Objects job's disk write
            # (the job says "done" the moment its assets commit) — re-render until the card knows it.
            text, deadline = "", time.time() + 120
            while time.time() < deadline:
                harness.goto("#m/mesh")
                page.wait_for_selector(".mesh-card", timeout=30000)
                page.wait_for_timeout(1200)
                text = page.locator(".mesh-grid").inner_text()
                if "versions" in text:
                    break
            made = box.api(f"/api/assets/{job_obj['outputs'][0]}")["asset"]
            assert_eq(made["kind"], "mesh", "the Objects job made no mesh")
            # The Objects form ran on the stepper's own picture: both modules' models are ONE creation —
            # the Collection shows it as one card (its current model is the Objects one).
            root = (made.get("meta") or {}).get("group") or made["id"]
            ids = [item["asset"]["id"] for item in box.api(f"/api/groups/{root}")["assets"]]
            assert job_obj["outputs"][0] in ids and job_wiz["outputs"][0] in ids, \
                "one creation for the stepper's picture, its model, and the Objects model"
            # T20: the card no longer prints the engine line — the run's engine rides with the asset.
            engine = (made.get("meta") or {}).get("engine") or (made.get("params") or {}).get("engine")
            assert_eq(engine, "hunyuan", "the Objects model did not run on Hunyuan 3D")
            assert "versions" in text, f"the stepper's model rides as an older version: {text[:300]}"
            cards = page.locator(".mesh-card")
            assert_eq(cards.count(), 1, "one card for the one creation both modules worked on")
        harness.step("Mesh: one Collection card for the creation both modules worked on", merged_results)

        # ---------- (c) screenshots at both sizes ----------
        def screenshots():
            harness.goto("#library")
            page.set_viewport_size({"width": 1300, "height": 900})
            page.wait_for_timeout(600)
            shot(page, "library-1300x900.png")
            harness.goto("#m/mesh")
            page.wait_for_selector(".stepper .step", timeout=30000)
            shot(page, "mesh-1300x900.png")
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(600)
            shot(page, "mesh-390x844.png")
            harness.goto("#library")
            page.wait_for_selector(".lib-bar", timeout=20000)
            shot(page, "library-390x844.png")
            page.set_viewport_size({"width": 1300, "height": 900})
        harness.step("screenshots of Library and Mesh at 1300x900 and 390x844", screenshots)

        # ---------- (d) the phone ----------
        def phone_bar():
            page.set_viewport_size({"width": 390, "height": 844})
            harness.goto("#library")
            page.wait_for_selector(".lib-bar", timeout=20000)
            no_side_ways(harness, "the Library")
            assert page.locator("#box-name").is_hidden(), "the title is hidden on a phone"
            room = page.evaluate("() => { const el = document.getElementById('nav-tabs'); return el.scrollWidth > el.clientWidth; }")
            assert_eq(room, True, "the tab row does not scroll sideways on its own at 390 px")
            for label in TABS:
                link = page.locator(f"#nav-modules .nav-link:has-text('{label}')")
                link.click()
                page.wait_for_selector("#workspace .view, #workspace .lib-bar", timeout=30000)
                page.wait_for_selector(f"#nav-modules .nav-link[aria-current='page']:has-text('{label}')",
                                       timeout=30000)
            no_side_ways(harness, "the tab row")
            harness.goto("#m/mesh")
            page.wait_for_selector(".stepper .step", timeout=30000)
            no_side_ways(harness, "the Mesh panel")
            page.set_viewport_size({"width": 1300, "height": 900})
        harness.step("390x844: no page scroll, the tab row scrolls, every tab reachable", phone_bar)

        harness.step("the tabs page prints no null/undefined", lambda: harness.scan_no_null("the tabs page"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
