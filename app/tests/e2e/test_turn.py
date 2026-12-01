#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for turning a model to face the front, right in the studio.

Characters: Upload a GLB with "It is facing: facing away (180°)" → the panel turns the file once at upload
(meta.turned 180, the tile's thumbnail drawn from the turned model, the turnaround app not involved) →
Rig it with the select still on 180°: the imported run gets turn 0 — the file is never turned twice.
Asset view: the 3D view's Turn group turns the file (⟲ 90° then ⟳ 90° records 90 + 90, the download link
gets its cache-buster, the viewer reloads the model). The rigged model's view turns too, and its toast
says the rig must be redone, offering Rig it.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_turn.py
"""
import json
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

GLB_SCRIPT = '''
import sys
import trimesh
from PIL import Image
mesh = trimesh.creation.box(extents=(0.8, 1.7, 0.4))          # a standing figure's proportions
mesh.apply_translation((0.3, -1.0, 0.2))                      # off-centre: a 180° turn flips x and z
points = mesh.vertices[:, :2]
uv = (points - points.min(0)) / (points.max(0) - points.min(0))
image = Image.new("RGB", (8, 8), (60, 110, 200))
image.putpixel((3, 3), (240, 220, 60))                        # a yellow patch, so the texture is real
mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.texture.SimpleMaterial(image=image))
mesh.export(sys.argv[1], file_type="glb")
'''


def glb_bytes():
    """One small real textured .glb, built in a temp dir with the Hunyuan3D venv's trimesh (CPU only)."""
    with tempfile.TemporaryDirectory() as folder:
        script, out = Path(folder) / "make_glb.py", Path(folder) / "model.glb"
        script.write_text(GLB_SCRIPT)
        answer = subprocess.run([support.HY_PYTHON, "-I", str(script), str(out)],
                                capture_output=True, text=True, timeout=180)
        if answer.returncode != 0 or not out.is_file():
            raise SystemExit(f"no test GLB: {answer.stderr[-300:]}")
        return out.read_bytes()


def position_bounds(data):
    """The GLB's POSITION accessor min/max — the model's corners, read from its JSON chunk alone."""
    assert data[:4] == b"glTF", "the box's answer is not a glTF binary"
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    # The fixture is one mesh: the first primitive's POSITION accessor holds every corner, with min/max stored.
    accessor = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    return [accessor["min"], accessor["max"]]


def await_thumb(box, asset_id, seconds=120):
    """The studio renders a mesh's picture on a background thread: wait for meta.thumb to land."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        meta = box.api(f"/api/assets/{asset_id}")["asset"].get("meta") or {}
        if meta.get("thumb"):
            return meta["thumb"]
        time.sleep(1.0)
    raise SystemExit(f"the uploaded model {asset_id} never got a thumbnail")


def fake_runs(box):
    with urllib.request.urlopen(f"http://127.0.0.1:{box.turnaround_port}/api/runs", timeout=10) as response:
        return json.loads(response.read()).get("runs") or []


def main():
    box = support.Box(mixamo=20, mixamo_dir=None).start()
    harness = support.Harness(box, "turn")
    try:
        page = harness.page

        def toast_with(text, timeout=30000):
            """A toast by its own words: toasts stack, so reading "the last one" reads the wrong note."""
            page.wait_for_selector(f"#toast .message:has-text('{text}')", timeout=timeout)
            return page.locator(f"#toast .message:has-text('{text}')").last.inner_text()
        original = glb_bytes()
        base_min, base_max = position_bounds(original)
        hero_id, rigged_id = "", ""

        # ---------- (a) upload facing away: the stepper turns the file once, at upload ----------
        harness.goto("#m/mesh")
        harness.page.wait_for_selector(".stepper .step", timeout=30000)

        def upload():
            nonlocal hero_id
            page.locator("button:has-text('Have a .GLB?')").click()
            page.locator("input.mesh-upload").set_input_files(
                [{"name": "hero.glb", "mimeType": "model/gltf-binary", "buffer": original}])
            harness.pick_option("facing away (180°)")   # the facing select appears once a .GLB is picked
            page.locator("button:has-text('Use it')").click()
            note = toast_with("turned 180°", timeout=90000)   # the GLB build is the slow trimesh path
            assert "face the front" in note, f"the upload answered: {note}"
            hero_id = [item["id"] for item in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                       if (item.get("params") or {}).get("source") == "hero.glb"][0]
        harness.step("(a) uploading with 'facing away (180°)' turns the model at upload", upload)

        def turned_once():
            asset = box.api(f"/api/assets/{hero_id}")["asset"]
            assert_eq((asset.get("meta") or {}).get("turned"), 180, "meta.turned should record the one turn")
            assert "turn-180" in (asset.get("tags") or []), f"the facing tag should stay for the import: {asset.get('tags')}"
            assert not (asset.get("meta") or {}).get("turnaround_run"), "the upload must not reach the turnaround app"
            mine = position_bounds(urllib.request.urlopen(f"{box.base}/files/{hero_id}", timeout=30).read())
            flipped = [[-base_max[0], base_min[1], -base_max[2]], [-base_min[0], base_max[1], -base_min[2]]]
            assert_eq([round(value, 4) for value in mine[0]], [round(value, 4) for value in flipped[0]],
                      "the file's x and z are negated (a +Y 180° turn), y kept")
        harness.step("(a) the file is turned once: meta.turned 180, the tag kept, x and z negated", turned_once)

        def thumbnail():
            await_thumb(box, hero_id)          # the thumbnail is redrawn from the turned file
            page.goto(f"{box.base}/#library")
            page.locator(".lib-bar button.chip:has-text('mesh')").click()
            page.wait_for_timeout(700)
            page.locator(".lib-bar button.chip:has-text('drafts')").click()   # every file as a tile, drafts included
            page.wait_for_selector(".lib-grid .named-thumb", timeout=30000)
            page.wait_for_selector(".lib-grid .named-thumb img.mesh-thumb", timeout=30000)
        harness.step("(a) the library tile shows the picture the box drew of the turned model", thumbnail)

        # ---------- (b) the 3D view's Turn group: ⟲ 90° then ⟳ 90° ----------
        def open_model():
            page.goto(f"{box.base}/#asset/{hero_id}")
            page.wait_for_selector(".viewer3d canvas", timeout=30000)
        harness.step("(b) the model opens with its 3D view", open_model)

        def turn_left():
            page.locator("button:has-text('⟲ 90°')").click()
            toast_with("Turned 90° left")
            # A left quarter turn from the upload's 180° lands on 90°: the total adds up mod 360.
            assert_eq((box.api(f"/api/assets/{hero_id}")["asset"].get("meta") or {}).get("turned"), 90,
                      "meta.turned should add the turn up (180 + 270 = 90)")
        harness.step("(b) ⟲ 90° turns the file and says so", turn_left)

        def turn_right():
            page.locator("button:has-text('⟳ 90°')").click()
            toast_with("Turned 90° right")
            asset = box.api(f"/api/assets/{hero_id}")["asset"]
            assert_eq((asset.get("meta") or {}).get("turned"), 180, "a left and a right quarter turn cancel out")
            mine = position_bounds(urllib.request.urlopen(f"{box.base}/files/{hero_id}", timeout=30).read())
            flipped_min = [-base_max[0], base_min[1], -base_max[2]]
            assert_eq([round(value, 4) for value in mine[0]], [round(value, 4) for value in flipped_min],
                      "the file is back to the upload's turned state, corner for corner")
            busted = page.locator(".view a[href*='turned=']").count()
            assert busted >= 1, "the viewer's download link should point at the fresh file"
            page.wait_for_selector(".viewer3d canvas", timeout=30000)
        harness.step("(b) ⟳ 90° lands back home; the viewer reloaded the turned file", turn_right)

        # ---------- (c) rig it from the stepper: the import must not turn it again ----------
        harness.goto("#m/mesh")
        harness.page.wait_for_selector(".stepper .step", timeout=30000)

        def rig():
            page.locator(".mesh-card:has-text('hero.glb') .mesh-card-name").click()   # T22: the card opens the Preview
            page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=60000)
            page.locator(".mesh-preview-head button:has-text('Edit')").click()        # …and the flow opens from Edit
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=60000)
            page.locator(".step.open").get_by_role("button", name="It is a character").click()
            page.locator(".step.open").get_by_role("button", name="Next: Rig").click()
            page.locator(".step.open").get_by_role("button", name="Automatic").click()
            page.locator(".step.open .step-actions button.primary").click()   # Next: Rig & animate
            page.wait_for_selector(".step.open .jstep", timeout=30000)
        harness.step("(c) the stepper rigs the uploaded model (Automatic)", rig)
        job_rig = box.newest_job(seconds=40)
        done_rig = box.wait_job(job_rig, 180)
        harness.step("(c) the rig job runs on the imported model", lambda: assert_eq(
            done_rig["status"], "done", f"the rig job {job_rig} ended {done_rig['status']}: {done_rig.get('error')}"))

        def import_turn_zero():
            runs = [run for run in fake_runs(box) if "hero" in str(run.get("name"))]
            assert runs, f"the uploaded model made no import run: {[r.get('name') for r in fake_runs(box)]}"
            assert_eq(runs[0].get("turn"), 0,
                      "a model the studio already turned imports with turn 0 — no second turn")
            rigged = [item for item in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                      if (item.get("meta") or {}).get("rigged") and hero_id in (item.get("parents") or [])]
            assert rigged, "the rig job made no rigged model under the uploaded one"
        harness.step("(c) the turnaround app's import got turn 0", import_turn_zero)

        # ---------- (d) the rigged model's view: Turn there too, and it says the rig must be redone ----------
        rigged_id = [item["id"] for item in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                     if (item.get("meta") or {}).get("rigged") and hero_id in (item.get("parents") or [])][0]

        def open_rigged():
            page.goto(f"{box.base}/#asset/{rigged_id}")
            page.wait_for_selector(".animate-panel", timeout=30000)
            page.wait_for_selector(".turn-group button", timeout=30000)
        harness.step("(d) the rigged model opens with its Turn buttons", open_rigged)

        def turn_rigged():
            page.locator(".turn-group button:has-text('180°')").last.click()
            note = toast_with("rig it again")
            assert "Turned 180°" in note, f"the toast reads: {note}"
            page.wait_for_selector("#toast button:has-text('Rig it')", timeout=10000)
            asset = box.api(f"/api/assets/{rigged_id}")["asset"]
            # The rigged model inherits the model's meta (its turn 180); its own 180 turn adds up to 360 = 0.
            assert_eq((asset.get("meta") or {}).get("turned"), 0, "the rigged model records its turn (180 + 180)")
            run = str((asset.get("meta") or {}).get("turnaround_run") or "")
            assert run, "the rigged model lost its turnaround run"
            assert_eq([r.get("turn") for r in fake_runs(box) if r.get("name") == run], [180],
                      "the app turned its copy of the model too")
            old = list((box.tmp / "turnaround" / "out" / run).glob("rig-old-*"))
            assert old, "the run's stale rig should be set aside"
        harness.step("(d) turning a rigged model says its rig must be redone and offers Rig it", turn_rigged)

        harness.step("the turn page prints no null/undefined", lambda: harness.scan_no_null("the turn views"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
