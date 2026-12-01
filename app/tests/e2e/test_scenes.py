#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E scenes: new scene, add two clips, drag to reorder, export, and the exported cut lands in the library.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_scenes.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

SCENE = "Fox Courtyard"


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "scenes")
    try:
        page = harness.page
        harness.goto()

        def uploads():
            box.upload("clip-one.mp4", support.mp4_bytes(1, tone=330))
            box.upload("clip-two.mp4", support.mp4_bytes(1, tone=660))
            clips = box.api("/api/assets?kind=video&limit=10")["assets"]
            assert_eq(len(clips), 2, "the two test clips are not both in the library")
        harness.step("upload two clips for the scene", uploads)
        first, second = box.api("/api/assets?kind=video&limit=2")["assets"][1], \
            box.api("/api/assets?kind=video&limit=2")["assets"][0]

        harness.goto("#scenes")
        page.wait_for_selector("button:has-text('+ New scene')", timeout=20000)

        def new_scene():
            page.locator("button:has-text('+ New scene')").click()
            page.wait_for_selector(".modal-back [placeholder='Scene name']", timeout=15000)
            harness.field("Scene name").fill(SCENE)
            page.keyboard.press("Enter")
            page.wait_for_selector(".modal-back", state="detached", timeout=15000)
            page.wait_for_selector("button:has-text('+ Add clip')", timeout=20000)
        harness.step("new scene: a name in the modal, the strip editor opens", new_scene)

        def add_clips():
            for want in (1, 2):   # the picker lists newest first: take the newest, then the one under it
                page.locator("button:has-text('+ Add clip')").click()
                page.wait_for_selector(".modal-back .grid .thumb", timeout=15000)
                page.locator(".modal-back .grid .thumb").nth(want - 1).click()
                page.wait_for_selector(".modal-back", state="detached", timeout=15000)
                page.wait_for_selector(f".strip .clip >> nth={want - 1}", timeout=15000)
            assert_eq(page.locator(".strip .clip").count(), 2, "the strip does not hold 2 clips")
        harness.step("add two clips through the library picker", add_clips)

        def saved_order():
            page.wait_for_timeout(1400)          # the strip's debounced save (900 ms)
            scene = box.api("/api/scenes")["scenes"][0]
            order = [clip["asset"] for clip in scene["clips"]]
            assert_eq(order, [second["id"], first["id"]], "the saved strip order")
        harness.step("the strip saves both clips in order", saved_order)

        def reorder():
            page.evaluate("""async () => {
                const cards = [...document.querySelectorAll('.strip .clip')];
                cards[0].dispatchEvent(new DragEvent('dragstart', { bubbles: true }));
                cards[1].dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true }));
                cards[1].dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true }));
            }""")
            page.wait_for_timeout(1400)
            scene = box.api("/api/scenes")["scenes"][0]
            order = [clip["asset"] for clip in scene["clips"]]
            assert_eq(order, [first["id"], second["id"]], "dragging the first clip onto the second did not reorder")
            labels = page.locator(".strip .clip .clip-n").all_inner_texts()
            assert_eq(labels, ["1", "2"], "the strip labels did not follow the order")
        harness.step("drag the first clip onto the second: the order changes", reorder)

        def export():
            page.locator("button:has-text('Export')").click()
            page.wait_for_selector(".scene-editor span:has-text('Exported')", timeout=90000)
            note = page.locator(".scene-editor span:has-text('Exported')").inner_text()
            assert ".mp4" in note or "export-" in note, f"the export line reads {note!r}"
        harness.step("Export queues the cut and reports the new asset", export)
        cut = box.api("/api/assets?kind=video&limit=20")["assets"]
        exported = [a for a in cut if (a.get("params") or {}).get("action") == "export"]
        harness.step("the exported cut is a video asset in the library",
                     lambda: assert_eq(len(exported), 1, "the export did not produce exactly one clip"))
        scene_id = box.api("/api/scenes")["scenes"][0]["id"]
        harness.step("the export names the clip after the scene and keeps the scene's id",
                     lambda: (assert_eq(exported[0]["params"]["scene"], scene_id, "the export lost the scene id"),
                              assert_eq(exported[0]["prompt"], SCENE, "the exported clip is not named after the scene")))

        def plays():
            page.locator("button:has-text('▶ Play')").click()
            page.wait_for_selector(".player video", timeout=20000)
            label = page.locator(".player .label").inner_text().lower()
            assert "playing clip 1 of 2" in label, f"the player says {label!r}"
            page.locator(".player button:has-text('Stop')").click()
        harness.step("▶ Play starts the sequential player on clip 1", plays)

        harness.step("the scenes page prints no null/undefined", lambda: harness.scan_no_null("the Scenes view"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
