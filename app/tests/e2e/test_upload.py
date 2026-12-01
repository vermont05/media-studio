#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E for starting from an uploaded .GLB, on the Mesh stepper (T19).

(a) Start's "Have a .GLB?" row: a real textured .glb (built with trimesh in a temp dir) lands as a tagged
    mesh asset and the stepper opens at its Model step; the collection shows its card with the thumbnail
    the box rendered. The Model step asks what the model is ("It is a character").
(b) Facing 90° + Automatic rig: the turnaround app imports the model as a run of its own (hero-import),
    rigs it, and the rig job works inside the Animate step; the rigged model lands with its badge.
(c) Animate: the imported model's own clips play; two library clips bake into a new model.
(d) Objects: the advanced box's Retexture row takes the uploaded crate.glb + one picture and paints it.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_upload.py
"""
import json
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
points = mesh.vertices[:, :2]
uv = (points - points.min(0)) / (points.max(0) - points.min(0))
image = Image.new("RGB", (8, 8), (60, 110, 200))
image.putpixel((3, 3), (240, 220, 60))                        # a yellow patch, so the texture is real
mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.texture.SimpleMaterial(image=image))
mesh.export(sys.argv[1], file_type="glb")
'''


def await_thumb(box, asset_id, seconds=120):
    """The studio renders a mesh's picture on a background thread: wait for meta.thumb to land."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        meta = box.api(f"/api/assets/{asset_id}")["asset"].get("meta") or {}
        if meta.get("thumb"):
            return meta["thumb"]
        time.sleep(1.0)
    raise SystemExit(f"the uploaded model {asset_id} never got a thumbnail")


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


def nav_mesh(harness):
    harness.goto("#library")
    harness.goto("#m/mesh")
    harness.page.wait_for_selector(".stepper .step", timeout=30000)


def main():
    # No mixamo_dir, so /api/mixamo/* proxies the 20 clips the fake turnaround app exposes (as test_animate.py).
    box = support.Box(mixamo=20, mixamo_dir=None).start()
    harness = support.Harness(box, "upload")
    try:
        page = harness.page
        uploaded_id, rigged_id = "", ""

        # ---------- (a) "Have a .GLB?" lands the model and opens the stepper at its Model step ----------
        nav_mesh(harness)

        def upload():
            nonlocal uploaded_id
            page.locator("button:has-text('Have a .GLB?')").click()
            page.locator("input.mesh-upload").set_input_files(
                [{"name": "hero.glb", "mimeType": "model/gltf-binary", "buffer": glb_bytes()}])
            page.locator("button:has-text('Use it')").click()      # the upload happens on "Use it", not on pick
            page.wait_for_selector("#toast .message:has-text('hero.glb')", timeout=30000)
            note = harness.toast_text()
            assert "hero.glb" in note, f"the upload answered: {note}"
            page.wait_for_selector(".step.open .viewer3d canvas", timeout=60000)   # the Model step, its own viewer
            uploaded_id = [item["id"] for item in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                           if (item.get("params") or {}).get("source") == "hero.glb"][0]
            await_thumb(box, uploaded_id)          # the studio renders the picture on a background thread
        harness.step("(a) Have a .GLB? lands the model and opens the Model step with its 3D view", upload)

        def tagged():
            asset = box.api(f"/api/assets/{uploaded_id}")["asset"]
            assert_eq(asset["kind"], "mesh", "the upload is not a mesh")
            assert "character-mesh" in (asset.get("tags") or []), f"the upload's tags: {asset.get('tags')}"
            assert_eq((asset.get("params") or {}).get("source"), "hero.glb", f"the upload's params: {asset.get('params')}")
            assert not (asset.get("meta") or {}).get("turnaround_run"), "a model just uploaded already has a turnaround run"
            check = page.locator(".mesh-check").inner_text()
            assert "the model came from a .GLB" in check, f"the Model step asks what the model is: {check}"
            assert page.get_by_role("button", name="It is a character").is_visible(), "the Model step answers it"
        harness.step("(a) the uploaded model is a tagged mesh asset; the Model step asks what it is", tagged)

        def chip_on(label):
            """The lib-bar chips toggle and their state survives a reload — press only when not pressed."""
            chip = page.locator(f".lib-bar button.chip:has-text('{label}')").first
            if chip.get_attribute("aria-pressed") != "true":
                chip.click()
                page.wait_for_timeout(400)

        def card_with_thumb():
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card:has-text('hero.glb')", timeout=30000)
            card = page.locator(".mesh-card:has-text('hero.glb')")
            assert "Static mesh" in card.inner_text(), f"an unrigged upload reads static: {card.inner_text()[:200]}"
            harness.goto("#library")                                              # the tile pictures live in the library
            chip_on("mesh")                                                       # the library draws mesh pictures
            chip_on("drafts")                                                     #  … onto every tile, drafts included
            page.wait_for_selector(".lib-grid .named-thumb img.mesh-thumb", timeout=60000)
            harness.goto("#m/mesh")
        harness.step("(a) the collection card shows the upload; the library drew its picture", card_with_thumb)

        # ---------- (b) "It is a character" + facing 90° + Automatic: import as its own run, then rig ----------
        nav_mesh(harness)
        page.locator(".mesh-card:has-text('hero.glb') .mesh-card-name").click()   # T22: the card opens the Preview
        page.wait_for_selector(".mesh-preview .viewer3d canvas", timeout=60000)
        page.locator(".mesh-preview-head button:has-text('Edit')").click()        # …and the flow opens from Edit
        page.wait_for_selector(".step.open .viewer3d canvas", timeout=60000)

        def rig():
            # The upload's facing: recorded at upload time. The hero came in facing front; the rig step keeps it.
            page.locator(".step.open").get_by_role("button", name="It is a character").click()
            page.locator(".step.open").get_by_role("button", name="Next: Rig").click()
            page.locator(".step.open").get_by_role("button", name="Automatic").click()
            page.locator(".step.open .step-actions button.primary").click()        # Next: Rig & animate
            page.wait_for_selector(".step.open .jstep", timeout=30000)            # the rig works inside Animate
        harness.step("(b) It is a character → Automatic → the rig job works inside Animate", rig)
        job_rig = box.newest_job(seconds=90)
        done_rig = box.wait_job(job_rig, 240)
        harness.step("(b) the rig job runs to done", lambda: assert_eq(
            done_rig["status"], "done", f"the rig job {job_rig} ended {done_rig['status']}: {done_rig.get('error')}"))

        def imported():
            asset = box.api(f"/api/assets/{uploaded_id}")["asset"]
            meta = asset.get("meta") or {}
            assert_eq(meta.get("turnaround_run"), "hero-import", "the rig did not run on the model's own import run")
            assert_eq(meta.get("version"), "imported.glb", f"the run's model file: {meta.get('version')}")
            assert_eq(meta.get("turn"), 0, f"front-facing upload imported at 0°: {meta.get('turn')}")
            url = f"http://127.0.0.1:{box.turnaround_port}/api/runs"
            with urllib.request.urlopen(url, timeout=15) as response:
                listed = json.loads(response.read())["runs"]
            runs = [item for item in listed if item["name"] == "hero-import"]
            assert_eq(len(runs), 1, "the turnaround app does not list the imported run")
            assert_eq(runs[0]["status"], "done", f"the import run reads {runs[0]['status']}")
            assert "imported.glb" in str(runs[0]), f"the run lists no model: {runs[0]}"
        harness.step("(b) the model got a run of its own, recorded on the asset", imported)

        def rigged_card():
            nonlocal rigged_id
            page.wait_for_selector(".step.open .animate-panel", timeout=90000)     # Next: Rig & animate opened Animate
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card:has-text('Rigged character')", timeout=30000)
            meshes = box.api("/api/assets?kind=mesh&limit=60")["assets"]
            rigged = [item for item in meshes if (item.get("meta") or {}).get("rigged")]
            assert rigged, f"the rig job made no rigged mesh: {[item['id'] for item in meshes]}"
            rigged_id = rigged[0]["id"]
            assert_eq(rigged[0]["meta"].get("version"), "rigged/imported.glb", f"the rigged model: {rigged[0]['meta']}")
        harness.step("(b) the rigged model shows in the Collection with its badge", rigged_card)

        # ---------- (c) Animate: the imported model's own clips, then two library clips baked ----------
        def animate():
            card = page.locator(".mesh-card:has-text('Rigged character')").first
            card.locator(".mesh-card-name").click()   # T22: the card opens the Preview — the rigged one is the player
            page.wait_for_selector(".mesh-preview .animate-panel", timeout=30000)
            page.wait_for_selector(".animate-panel canvas", timeout=60000)
            page.wait_for_function("() => { const s = document.querySelector('.animate-status');"
                                   "return !!s && s.hidden; }", timeout=120000)
            page.wait_for_selector(".animate-clip", timeout=30000)
        harness.step("(c) ▶ Animate opens the player on the imported model's starter clips", animate)

        def bake():
            page.locator(".animate-tab:has-text('Mixamo')").click()
            page.wait_for_selector(".animate-lib-check", timeout=30000)
            page.locator(".animate-lib-check").nth(0).check()
            page.locator(".animate-lib-check").nth(1).check()
            page.locator("button.animate-download").click()
            page.wait_for_selector("#job-panel:not([hidden])", timeout=30000)
        harness.step("(c) two library clips ticked → Export queues the bake", bake)
        job_bake = box.newest_job(job_rig, seconds=30)
        done_bake = box.wait_job(job_bake, 240)
        harness.step("(c) the clip bake runs on the imported model", lambda: assert_eq(
            done_bake["status"], "done", f"the bake job {job_bake} ended {done_bake['status']}: {done_bake.get('error')}"))

        def baked_asset():
            made = box.api(f"/api/assets/{done_bake['outputs'][-1]}")["asset"]
            meta = made.get("meta") or {}
            assert_eq(meta.get("rigged"), True, "the baked model is not rigged")
            assert_eq(len(meta.get("clips") or []), 2, f"meta.clips: {meta.get('clips')}")
            assert_eq(meta.get("turnaround_run"), "hero-import", f"the bake ran on run {meta.get('turnaround_run')!r}")
            assert rigged_id in (made.get("parents") or []), \
                f"the baked model does not point at the rigged one: {made.get('parents')}"
        harness.step("(c) the baked model is a rigged mesh carrying its two clips", baked_asset)

        # ---------- (d) Objects' advanced Retexture row: the uploaded crate + one picture ----------
        nav_mesh(harness)

        def paint_source():
            harness.drop_file("paint.png", support.png_bytes(640, 480, tone=200))
            harness.toast_text()
        harness.step("(d) a picture to paint from is in the library", paint_source)

        def upload_object():
            page.locator("button:has-text('Have a .GLB?')").click()
            page.locator("input.mesh-upload").set_input_files(
                [{"name": "crate.glb", "mimeType": "model/gltf-binary", "buffer": glb_bytes()}])
            page.locator("button:has-text('Use it')").click()
            page.wait_for_selector("#toast .message:has-text('crate.glb')", timeout=30000)
            crate_id = [item["id"] for item in box.api("/api/assets?kind=mesh&limit=60")["assets"]
                        if (item.get("params") or {}).get("source") == "crate.glb"][0]
            await_thumb(box, crate_id)
            page.locator("button:has-text('+ New')").click()
            page.wait_for_selector(".mesh-card:has-text('crate.glb')", timeout=30000)
            harness.goto("#library")     # the card shows the cube icon until the box draws the mesh's picture: the library tiles have it
            chip_on("mesh")
            chip_on("drafts")
            page.locator(".lib-grid .named-thumb:has-text('crate.glb') img.mesh-thumb").first.wait_for(timeout=60000)
            harness.goto("#m/mesh")
        harness.step("(d) the crate lands in the Collection with its thumbnail", upload_object)

        def retexture():
            summary = page.locator("summary:has-text('All options (advanced)')")
            if summary.evaluate("el => !el.parentElement.open"):
                summary.click()
            page.wait_for_selector("button:has-text('Pick mesh'):visible", timeout=20000)
            page.locator("button:has-text('Pick mesh')").click()
            harness.pick_modal_pick("mesh", 0)                                      # newest mesh: the crate
            page.locator("button:has-text('Pick picture')").click()
            harness.pick_modal_pick("image", 0)                                     # newest picture: paint.png
            page.locator("button:has-text('Paint')").click()
        harness.step("(d) the advanced Retexture row takes the crate + one picture and queues the job", retexture)
        job_paint = box.newest_job(job_bake, seconds=60)
        done_paint = box.wait_job(job_paint, 240)
        harness.step("(d) the retexture job paints the uploaded mesh", lambda: assert_eq(
            done_paint["status"], "done", f"the job {job_paint} ended {done_paint['status']}: {done_paint.get('error')}"))

        def painted():
            made = box.api(f"/api/assets/{done_paint['outputs'][-1]}")["asset"]
            assert_eq(made["kind"], "mesh", "the retexture made no mesh")
            page.goto(f"{box.base}/#asset/{made['id']}")
            page.wait_for_selector(".viewer3d", timeout=30000)
        harness.step("(d) the repainted mesh is a new model with its 3D view", painted)

        harness.step("the Mesh page prints no null/undefined", lambda: harness.scan_no_null("the Mesh page"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
