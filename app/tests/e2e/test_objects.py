#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E objects module: photo → Make 3D from this photo → the mesh asset view (3D viewer + stage bar).

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_objects.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "objects")
    try:
        page = harness.page
        harness.goto()

        def drop():
            harness.drop_file("red-robot.png", support.png_bytes(640, 480, tone=200))
            note = harness.toast_text()
            assert "as an image asset" in note, f"the drop answered: {note}"
        harness.step("drop a photo of an object", drop)
        photo = box.api("/api/assets?kind=image&limit=1")["assets"][0]

        def use_the_photo():
            harness.goto(f"#asset/{photo['id']}")
            page.wait_for_selector("#detail .card:has-text('Use this asset') button", timeout=15000)
            page.locator("#detail button:has-text('Make 3D from this photo → mesh')").click()
            page.wait_for_selector(".view", timeout=20000)
            # Objects' photo → 3D form lives in the Mesh tab's "All options (advanced)": open it.
            page.locator("summary:has-text('All options (advanced)')").click()
            page.wait_for_selector(".view button.primary:has-text('Make 3D'):visible", timeout=20000)
            text = page.locator(".host-advanced").first.inner_text()
            assert photo["id"] in text, f"the Objects panel did not open with the photo picked:\n{text[:300]}"
        harness.step("the asset panel's action button opens Objects with that photo", use_the_photo)

        def make():
            harness.submit("Make 3D").click()
            page.wait_for_selector(".jstep", timeout=30000)
        harness.step("click Make 3D", make)

        job = box.wait_job(box.newest_job(), 180)
        harness.step("the job runs to done",
                     lambda: assert_eq(job["status"], "done", f"the job ended {job['status']}: {job['error']}"))

        def result():
            harness.goto("#m/mesh")
            page.wait_for_selector(".mesh-card", timeout=30000)
            # The card names the model by its name line (Shell.assetName); its title carries that name.
            made = box.api(f"/api/assets/{job['outputs'][0]}")["asset"]
            params, meta = made.get("params") or {}, made.get("meta") or {}
            name = params.get("name") or meta.get("label") or meta.get("title") or job["outputs"][0]
            assert page.locator(".mesh-card [title='" + str(name) + "']").count() == 1, \
                f"the mesh is not in the Collection:\n{page.locator('.mesh-grid').inner_text()[:300]}"
            assert page.locator(".mesh-card:has-text('Static mesh')").count() >= 1, "an object lands as a static-mesh card"
        harness.step("the mesh appears in the Collection of Outputs", result)

        def viewer():
            harness.goto(f"#asset/{job['outputs'][0]}")
            page.wait_for_selector(".viewer3d", timeout=30000)
            page.wait_for_selector(".stagebar .stage", timeout=30000)
            stages = page.locator(".stagebar .stage .chip")
            names = [stages.nth(i).inner_text() for i in range(stages.count())]
            assert len(names) == 4, f"the stage bar has {len(names)} slots: {names}"
            assert "Shape" in names[0], f"the stage bar opens with {names[0]!r}"
        harness.step("the mesh's asset view shows the 3D viewer and the stage bar", viewer)

        def stages_say_done():
            chips = page.locator(".stagebar .stage .chip")
            shape = chips.nth(0).inner_text()
            assert shape.startswith("✓"), f"Shape reads {shape!r}"
        harness.step("the stage bar marks Shape done for a mesh made on this box", stages_say_done)

        harness.step("the asset page prints no null/undefined", lambda: harness.scan_no_null("the mesh asset view"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
