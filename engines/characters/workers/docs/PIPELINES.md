# Turnaround pipelines

Every route the turnaround app (`app/server.py`, served on `:8090`) can take, from a request to the files on disk.

Everything here is read out of the code in this folder (with `file:function` citations) and out of the `meta.json` +
`job.log` of the runs in `out/` and `media/`. Times are the `seconds` those runs recorded, not guesses. Section 4 covers
the pipelines that live on other boxes.


> **Update 2026-11-11 18:50 — Pixal3D routes (C, D) now default to native Pixal3D.** `build_pixal3d()` calls
> `build_native_pixal3d()` unless the run's `texture` is `"supratex"` (the "Repaint with SUPRA-Tex" box, off by default):
> `~/pixal3d-native/run.py views/front.png pixal3d/native.glb --seed=42` (official TencentARC/Pixal3D, own venv, same
> settings as EM680's Mesh Studio: 1024 cascade, 12 steps a stage, 1M faces, 4096² texture; ~2.5 min, peak VRAM ~15 GB,
> RAM ~15 GB) → `solidify.py in --flip [--face-front]` (native faces −Z; builds `shape.glb` + the frame in solid.json)
> → `solidify.py back native.glb solid.json textured_pbr.glb` (the native textured model itself, only scaled/centred/
> turned — no repaint) → rig. Hands replacement needs a repaint, so with native texture the drawn hands are kept and the
> run notes why; hands now default **off** everywhere. The sections below describe the SUPRA-Tex route (`texture:
> "supratex"`), which is unchanged.

> **Update 2026-11-12 (T16) — the studio wizard, flow c, and a pose-only run.** The media-studio Characters panel is now
> a wizard of four steps (a picture → an A-pose → a ¾ view → the model); the whole old form is collapsed under
> **"All options (advanced)"** and works exactly as sections 1-4 describe. Two new routes are added below, **G** (a
> pose-only redraw, `POST /api/redraw`) and **H** (Pixal3D from one ¾-view A-pose picture, flow c), and `generate()`
> reads four new request keys — `posed`, `view`, `view_yaw`, and (for G) `pose_only`. Line citations in sections 1-6 are
> from the file as it stood on 2026-11-11; the new text cites the file as it stands now, so the older numbers sit a
> little low (the T16 code added ~160 lines to `server.py`).

## 0. The three Python environments, and the models

| Env | Path (default) | Used for |
| --- | --- | --- |
| Hunyuan venv (`HUNYUAN_PYTHON`) | `~/Hunyuan3D-2/.venv/bin/python` — `server.py:41` | `shape_mv.py`, `matte_views.py`, `view_drift.py`, `solidify.py`, `hand_density.py`, `analyze_sheet.py` |
| Wan2GP venv (`WAN_PYTHON`) | `~/Wan2GP/.venv/bin/python` — `server.py:43` | `pose_views.py`, `paint_mv.py`, `pixal3d_run.py` |
| RIG_PYTHON | `~/src/mia-env/bin/python` — `server.py:44` | `rig_joints.py`, `hands_template.py`, `paint_hands.py`, `transfer_paint.py` (Make-It-Animatable + MANO + trimesh) |
| Node | `~/opt/node/bin/node` + `~/src/rig-runner/rig_export.mjs` — `server.py:45-46` | the rig exporter (headless Chrome driving the Mesh2Motion rig page) |

Every step is launched by `run_step()` (`server.py:126`) with `ENV` (`server.py:82`, sets `U2NET_HOME` and
`PYTHONPATH=Hunyuan3D-2`), cwd = Wan2GP dir for Wan steps, repo root for the rest. Timeouts: `STEP_TIMEOUT` 30 min,
`POSE_TIMEOUT` 60 min, `RIG_TIMEOUT`/`EXPORT_TIMEOUT` 5 min (`server.py:52-56`).

Models used by each stage:

| Stage | Model | Where |
| --- | --- | --- |
| Sheet labelling | `openai/clip-vit-large-patch14` on CPU + rembg `birefnet-general` | `analyze_sheet.py:21,98-106,173` |
| A-pose redraw | WanGP `model_type="qwen_image_21_7B"` (Qwen Image Edit 2.1), 40 steps, guidance 4.0 | `pose_views.py:57-63` |
| Cut-out | rembg `birefnet-general` | `matte_views.py:40` |
| Multi-view shape | `tencent/Hunyuan3D-2mv`, subfolder `hunyuan3d-dit-v2-mv`, fp16, 50 steps, guidance 7.5, octree 380 | `shape_mv.py:39-64` |
| Multi-view paint | WanGP `MODEL_TYPE="hunyuan3d_21_paint"` (Hunyuan3D 2.1 Paint, int8), 8 views at 768, texture 2048 | `paint_mv.py:34,155-160,206` |
| Pixal3D shape | WanGP `model_type="pixal3d"`, 12 steps, guidance 7.5, `max_faces 500000` | `pixal3d_run.py:42` |
| SUPRA-Tex texture | WanGP `model_type="supratex_texture"`, 25 steps, `texture_size 2048`, `max_faces 0`, mesh passed as `custom_guide` | `pixal3d_run.py:44` |
| Hand model | MANO (`~/src/mano/mano_{left,right}.npz`, non-commercial research licence) | `mano_fit.py:1-17` |
| Skeleton | Make-It-Animatable PCAE: `joints_coarse.pth`, `joints.pth`, `bw.pth`, 52 Mixamo bones | `rig_joints.py:102-117` |
| Rigger | Mesh2Motion rig page in headless Chrome (`~/src/mesh2motion-app/dist` = `RIG_DIR`) | `rig_export.mjs:11-45`, `server.py:547-558` |

Pixal3D/SUPRA-Tex need a private WanGP setting: `pixal3d_run.py:19-25` writes `<out>/wangp-settings/wgp_config.json`
with `int8_kernels="triton"`, because "WanGP's default INT8 kernels (Comfy Kitchen CUTLASS) fail on Pixal3D's layers on
this card".

## 1. Decision table: what picks a route

`generate()` (`server.py:599-670`) is the whole decision. A request carries `engine` (`auto`/`pixal3d`/`multiview`),
`pose` (`drawn`/`apose`/`apose_view`), `styles`, `hands`, `keep`, `text`, and — from the studio wizard — `posed`
(the picture already stands in an A-pose, so nothing is re-posed and the hands may be replaced), `view`
(`"threequarter"`, the turn the picture was drawn at) and `view_yaw` (its angle in degrees).

Forced rules, in the order the code applies them:

1. `text` non-empty → `generate_from_text()` (`server.py:482-498`): `engine auto → pixal3d`, `pose` is **forced to
   `apose`**, `styles = ["pbr"]` for Pixal3D, `layout = "front"` for Pixal3D / `"four"` for multi-view.
2. `pose == "drawn"` with exactly 1 chosen view → `engine = "pixal3d"`: the single-picture model builds it straight
   from the picture, no pose step (flow d; `server.py:634-635`). It used to be rejected — *"Mark at least two
   views."* — and the studio forced `pose="apose"` so the user never saw that message; both are gone (T16).
3. `engine == "auto"` → `pixal3d` if exactly **one** view was chosen, else `multiview` (`server.py:444-445`).
4. `pose == "drawn"` with ≥2 chosen views → `engine = "multiview"`, whatever was asked (`server.py:446-447`).
5. `pose == "apose_view"` → `engine = "pixal3d"`, whatever was asked — *"only the single-picture model reads that"*
   (`server.py:448-449`).
6. `hands` are only read when `pose in ("apose","apose_view")`, or when `posed` is set — a wizard picture already in
   an A-pose is treated as one for the hands only (`server.py:645`) → **no hand replacement with plain `drawn`**.
7. `styles` are forced to `["pbr"]` for Pixal3D; for multi-view they are validated against `STYLES` and reordered into
   `STYLES` order (`server.py:450-454`) — so the first style in `STYLES` order is the one the rig is built from
   (`server.py:221`).
8. `layout` = `view` for `apose_view`, `front` for any Pixal3D run, else `POSE_LAYOUT = "four"` (`server.py:72,476`).
9. `references` (fed to `paint_mv.py --references`) = all four views for A-pose runs, only the chosen views for
   `drawn` (`server.py:473`).
10. With `pose == "drawn"` and exactly one side present, the app mirrors it to make the 4th view
    (`server.py:469-471`, recorded in meta as `mirrored`) — "the fourth view gives the shape step a better read of the
    far side".
11. The **studio** sends the request. It never sends `text`, sends `hands` only for A-pose poses (and for a wizard
    picture marked `posed`), and pins the engine to Pixal3D for a single view (`ui.js:65-72` in the old form). It used
    to rewrite `pose="drawn"` to `"apose"` when the sheet had fewer than 2 usable views; with rule 2 that is now just a
    log line ("Pixal3D builds the model straight from the picture", `api.py:679-682`). Full request shape in §4.3.
12. `view == "threequarter"` with `pose == "drawn"` → `engine = "pixal3d"` and `layout = "view"`, and `view_yaw` is
    kept in meta for `solidify.py` (**H**, flow c — the picture was drawn at a known angle, so the model is turned
    back to face front with that number, not measured; `server.py:631,638-639,666-667`).

| Input | engine request | pose | Result |
| --- | --- | --- | --- |
| Description (text) | auto / pixal3d | apose (forced) | **C** — Pixal3D front; styles `pbr` |
| Description (text) | multiview | apose (forced) | **B** — four-view turnaround drawn from the words |
| One picture | auto | apose | **C** (1 view → pixal3d) |
| One picture | auto | apose_view (UI "A-pose but keep perspective") | **D** |
| One picture | multiview | apose | **B** from a single drawing (missing views invented by Qwen) |
| One picture | auto | drawn (wizard "as drawn", flow d) | **C** straight from the picture — no pose step, no review (rule 2) |
| One ¾ picture (`view="threequarter"`, `posed`) | pixal3d | drawn | **H** — Pixal3D from one ¾ A-pose picture, `layout view`, the angle from `view_yaw` |
| Wizard redraw (`/api/redraw`) | — | — | **G** — the pose step only, the picture(s) out are the whole result |
| Sheet, ≥2 views labelled | auto | drawn | **A** (rule 4) — no pose step, no hands, no rig |
| Sheet, ≥2 views | auto / multiview | apose | **B** |
| Sheet, ≥2 views | pixal3d | apose | **C** — only the Front view is used downstream |
| Sheet, ≥2 views | any | apose_view | **D** (rule 5) |
| After the fact | — | — | **E** — autorig / rig / clips / OBJ zip |
| Objects tab | — | — | **F** — `media.py` object jobs (no A-pose/hands/rig) |

`analyze_sheet.py:196` is what labels a sheet: `labels = ["front"] if len(figures) == 1 else assign(...)` — a single
picture is *always* the front. A-pose runs always copy their originals into `original/` and their re-posed views into
`views/`; a `drawn` run writes its chosen mattes straight into `views/` (`server.py:460-465`).

Review gate: with `pose in APOSES` and no `pose_approved`, `process()` stops after the pose step with
`status="review"` (`server.py:165-181`); `review_pose()` (`server.py:501-524`) approves (`pose_approved=True`) or
redraws. Because `layout` is always `four`/`front`/`view` for the app, a redraw always rewrites the whole canvas
(`targets = ["four"]`, `server.py:517-518`) with a fresh random seed. **A `pose_only` run skips the gate** — it is the
wizard's redraw, and the wizard *is* the review: the run ends `done` with its new picture(s) in `views/` (§2 G).

## 2. Routes

Step names in **bold** are the meta `stage` strings the app reports (`server.py:166,183,187,203,209,218,247,272`),
matching `STAGE_NAMES` in `app/static/index.html:365`.

### A. Multi-view, as drawn — no pose step, no hands, no rig

`pose="drawn"`, engine `multiview`. Views come from the sheet as-is.

1. *(request)* `analyze()` → `analyze_sheet.py` (Hunyuan venv): CLIP + silhouette symmetry + foot direction label the
   figures front/left/back/right/skip; writes `work/<id>/figure_N.png`, `analysis.json`, `sheet.png`
   (`analyze_sheet.py:98-203`). The user fixes labels in the UI.
2. **shape** — `shape_mv.py views/ shape.glb` (Hunyuan venv): Hunyuan3D-2mv over the views that exist, 50 steps,
   `DegenerateFaceRemover(FloaterRemover(mesh))`. *Runs immediately — no review, no pose.*
3. **paint_\<style\>** — one `paint_mv.py views/ shape.glb <out> <flags> --references <refs>` (Wan2GP venv) per
   selected style, in `STYLES` order: `hybrid` → `--hybrid` → `textured_hybrid.glb`; `inferred` → no flag →
   `textured_inferred.glb`; `projection` → `--project` → `textured.glb` (`server.py:75,201-206`).
   `--hybrid` keeps generated paint and lays real sheet pixels only where the surface faces the front/back camera
   (`paint_mv.py:122-129,152`); `--project` replaces the front and back cameras' albedo with sheet pixels, baked at
   weight 200 / angle 82° (`paint_mv.py:39,151,193-199`); no flag = purely generated from the references
   (`paint_mv.py:58-70` multi-reference attention).

Files: `sheet.png`, `views/*.png`, `shape.glb`, one `textured_*.glb` per style + its report `<out>.json`
(`fits` IoU, `seconds`, `peak_vram_gib` — `paint_mv.py:218-220`). No `pose/`, no `hands/`, no `rigged/`.

Real times: `goku-styles-test` shape 105.1 s, `paint_hybrid` 172.2 s + `paint_inferred` 171.8 s;
`sheet-20261107-154427` shape 134.7 s, `paint_hybrid` 180.5 s (its meta shows `mirrored: "left"`, references
`front,right,back`). `bearded-apose*` runs are 122-152 s shape / 137-185 s paint.

Failure: any step raising `UserError` → meta `status="failed"`, `error` = last "error" line of `job.log`
(`server.py:118-135,226-229`). No partial cleanup — the files written so far stay.

### B. Multi-view, A-pose — four views in one image, + review, + optional hands, + rig

`pose="apose"`, engine `multiview`, `layout="four"`, `pose_targets=["four"]`.

1. **pose** — `pose_views.py original/ pose/ --targets=four --keep=… --seed=… --layout=four` (Wan2GP venv):
   all four views on one 2048×1024 canvas (`FOUR_SLOTS` 640/384/640/384, `pose_views.py:23,112-135`), one Qwen Image
   Edit 2.1 call → `pose/four.png`. A missing side starts from the mirrored other side; nothing to start from is left
   blank with "Where a view is missing, draw it so it matches the others exactly."
2. *(same stage)* `matte_views.py pose/ views/` (Hunyuan venv): cuts `four.png` at the emptiest column near each slot
   boundary (`matte_views.py:23-33,46-50`), rembg + `clean_matte` → `views/front|right|back|left.png`.
3. *(same stage)* `view_drift.py views/ --json drift.json --overlay drift.png` (Hunyuan venv) — how well the views
   line up as the shape model frames them; **a failure here is swallowed** (`server.py:174-178`).
   Then `status="review"`; nothing further until `review_pose` approves.
4. **shape** — `shape_mv.py views/ shape.glb` (Hunyuan venv) — same as route A, over all four views.
5. **paint_\<style\>** — same as route A, with `--references front,right,back,left`.
6. **hands** (only if `hands` given) — `replace_hands()` (`server.py:308-350`), all in `hands/`, and the originals are
   copied there as `before_shape.glb`, `before_<output>.glb` first:
   1. `rig_joints.py hands/before_<first output> hands/before.joints.json` (RIG_PYTHON) — Make-It-Animatable joints
      + `<name>.weights.bin`.
   2. `hands_template.py shape.glb before.joints.json hands/mano.glb --source mano --fingers 4|5
      --finger-thickness --wrist-thickness --hand-smooth --report hands/fit.json` (RIG_PYTHON): fits a MANO hand per
      side (`mano_fit.py`), merges it into the body as one closed surface, saves `hands/mano.hands.npz`.
   3. `hand_check(fit.json)` (`server.py:290-305`) — not one closed surface / >1000 dropped faces / a spike / body
      shape moved / body volume off by >3 % / an arm touching the body ⇒ raise.
   4. `hand_density.py hands/mano.glb mano.hands.npz before.joints.json hands/shape.glb --max-faces 150000`
      (Hunyuan venv, pymeshlab isotropic remesh of the hands at the body's edge length) → `density.json`; not
      watertight or more than 1 piece ⇒ raise.
   5. per style: `paint_mv.py views/ hands/shape.glb hands/<output> <flags> --references …` (Wan2GP venv) →
      `transfer_paint.py hands/before_<output> hands/<output> hands/copied_<output>` (RIG_PYTHON: every texel whose
      surface point lies on the original surface takes the original colour, so the drawn arm's pixels stop landing on
      hips/shorts — `transfer_paint.py:1-9`) → `paint_hands.py hands/copied_<output> before.joints.json
      hands/final_<output> --hands mano.hands.npz` (RIG_PYTHON: paints the new hands with the forearm's skin tone per
      angle bin, fading in from the wrist — `paint_hands.py:1-10`).
   6. Only after all of it: `hands.npz`, `shape.glb` and the finished `textured_*.glb` replace the run's copies;
      stale `*.joints.json`/`*.weights.bin` are deleted and `rigged/` is removed, so the rig is rebuilt
      (`server.py:339-350`).
   **A failure keeps the drawn hands**: meta `hands_error = "The original hands were kept: …"`, shown in the run's
   notes, and the pre-hand `shape.glb`/`textured_*.glb` stay in place (`server.py:208-215`).
7. **rig** — `rigged_glb(run, <first style's output>)` (`server.py:547-558`): `node rig_export.mjs
   http://localhost:8090 <run> <file> out/<run>/rigged/<file>`; headless Chrome opens `/rig/create.html?model=…`,
   waits for "Auto-rig(ged|failed)", clicks *bind pose*, ticks `Idle A,Walk,Run,Jump,Fighting Idle,Angry`
   (`rig_export.mjs:8,16-31`), clicks export, waits up to 2 min for the download, copies it. The rig page calls
   `api/autorig` on the app, which runs `rig_joints.py` for that GLB.
   **A rig failure keeps the finished model**: meta `rig_error`, status stays `done` (`server.py:217-225`).

Real times: `goku-four-app` (four layout, hands on) pose 458.9 s → shape 138.0 s → paint_hybrid 190.0 s → rig 16.4 s;
its `hands/` shows the full chain, and `goku-hands-app` recorded **hands 310.3 s**. `goku-app-test` (older split
layout, no hands) pose 233.0 / shape 136.5 / paint 198.4.

### C. Pixal3D, A-pose front — one picture or a description

`engine="pixal3d"`, `pose="apose"`, `layout="front"`, `styles=["pbr"]`. Whole route = `build_pixal3d()`
(`server.py:232-287`). Only `views/front.png` is used from here on.

1. **pose** — `pose_views.py original/ pose/ --targets=four --layout=front --text=…` (Wan2GP venv):
   with a drawing → one 768×1024 `pose/front.png`, "Redraw this exact same character in a neutral A-pose, seen
   straight from the front" (`pose_views.py:93-101`); from a description → the same with no image reference
   (`pose_views.py:103-104`). `matte_views.py` → `views/front.png`. `view_drift.py` is **skipped** (one view has
   nothing to drift from, `server.py:175`). Then review, as in B.
2. **shape** — `pixal3d_run.py shape views/front.png pixal3d/raw.glb` (Wan2GP venv): Pixal3D builds a mesh **in the
   picture's camera** (`pixal3d_run.py:4`).
3. **shape** — `solidify.py in pixal3d/raw.glb pixal3d/solid.glb` (Hunyuan venv): union of Pixal3D's overlapping
   shells rebuilt on a 0.004 grid (sealing retries at 2→3→4→6 closing iterations, `solidify.py:56-83`), centred and
   scaled like a Hunyuan3D shape (largest side 1.99), decimated to 400 000 faces; writes the transform + Pixal3D's
   camera to `pixal3d/solid.json` (`solidify.py:118-141`). Copied to `shape.glb`.
4. **hands** (optional, *before* the texture, so SUPRA-Tex paints the new fingers from the picture along with
   everything else — `server.py:233-235`): `rig_joints.py pixal3d/solid.glb pixal3d/before.joints.json`
   (RIG_PYTHON) → `hands_template.py … --source mano …` (RIG_PYTHON, writes `pixal3d/mano.glb`,
   `pixal3d/mano.hands.npz`, `fit.json`) → `hand_check` → `hand_density.py … --max-faces 150000` (Hunyuan venv,
   `density.json`) → `pixal3d/hands_shape.glb` becomes the run's `shape.glb`, `hands.npz` is copied to the run dir,
   `mano.glb` deleted (`server.py:246-268`). Failure ⇒ `hands_error`, `joints=None`, drawn hands kept.
5. **paint_pbr** — `solidify.py out shape.glb pixal3d/solid.json pixal3d/texture_in.glb` (Hunyuan venv): back into
   Pixal3D's camera, with the camera written into the GLB's `asset.extras` so **SUPRA-Tex paints it pixel-aligned**
   (`solidify.py:7-8,147-159`).
6. **paint_pbr** — `pixal3d_run.py texture pixal3d/texture_in.glb views/front.png pixal3d/texture_out.glb`
   (Wan2GP venv): SUPRA-Tex PBR, 2048 texture.
7. **paint_pbr** — `solidify.py back pixal3d/texture_out.glb pixal3d/solid.json pixal3d/textured.glb`
   (Hunyuan venv): back to the pipeline's frame, texture kept.
8. **paint_pbr** — if hands succeeded: `paint_hands.py pixal3d/textured.glb pixal3d/before.joints.json
   textured_pbr.glb --hands hands.npz` (RIG_PYTHON); otherwise `pixal3d/textured.glb` is copied to
   `textured_pbr.glb` (`server.py:277-280`). Scratch (`texture_in/out.glb`, `textured.glb`, `hands_shape.glb`) is
   deleted, stale joints and `rigged/` are removed.
9. **rig** — `rigged_glb(run, "textured_pbr.glb")` as in B7, always attempted for A-pose runs; failure only sets
   `rig_error` (`server.py:186-194`).

Real times: `single-goku` pose 137.3 / shape 77.6 / hands 93.8 / paint_pbr 58.9 / rig 17.7;
`mr-incredible-hands-2` 144.0 / 76.4 / 94.4 / 55.6 / 18.6; `text-explorer` (from text) 84.4 / 104.6 / 131.0 / rig 19.0;
`sheet-20261111-113702` (hands off) 149.6 / 75.5 / 54.6 / 21.4. So ≈2.5 min of GPU work after approval without hands,
≈4-5 min with them — matching the UI's "About 4 minutes after you approve the picture" (`index.html:185`).

There is **no native Pixal3D texture on this box**: the app only ever runs Pixal3D for *shape* and SUPRA-Tex for
*texture* (`pixal3d_run.py:41-45`). The one-box shape+texture pair is EM680's Mesh Studio (§4).

### D. Pixal3D, A-pose keeping the picture's perspective — `apose_view`

Same as C with three differences (`server.py:241`, `pose_views.py:77-92`, `solidify.py:113,121-122,132-137`):

1. **pose** uses `--layout=view`: "Change only the pose of the arms and legs to a neutral A-pose … The camera does
   not move … **This is not a front view.**", negative prompt `"front view, facing the camera, symmetrical pose"`.
   (Note in the code: on a three-quarter Mewtwo, plain "redraw in A-pose" turned it front-facing **and dropped the
   tail every time**; the camera-preserving wording kept the angle in 2 prompts × 2 seeds.)
2. **shape** runs `solidify.py in … --face-front`: `facing_yaw()` measures the shoulder line of the A-pose figure
   and returns the yaw that turns it to face +Z; the turn is applied **after** the union (turning the raw shells
   broke sealing) and saved as `yaw_degrees` in `solid.json`.
3. **paint_pbr**: `solidify.py out` undoes the yaw (SUPRA-Tex paints in the picture's camera) and `solidify.py back`
   applies it again, so `shape.glb`/`textured_pbr.glb` face front for the hands and the rig.

Real times: `mewtwo-perspective-2` pose 146.0 / shape 113.8 / paint_pbr 67.3 / rig 24.1, hands **failed**
(`hands_error: "The original hands were kept: part of the new mesh came loose."` → the `hand_check` dropped-faces
rule, `server.py:295-296`); its `pixal3d/` keeps `mano.glb`, i.e. nothing after the check was used.
`mewtwo-perspective` (hands on, succeeded): pose 140.3 / shape 118.2 / **hands 116.0** / paint_pbr 96.7 / rig 20.9.

### E. Rig / animate / export clips, after the fact

All of these are lazy and cached by mtime: they build once per model, and every route deletes `rigged/` + stale
joints whenever a model is rebuilt.

- **Auto-rig** — `POST /api/autorig` → `auto_rig()` (`server.py:578-592`): `rig_joints.py <file>.glb <stem>.joints.json`
  (RIG_PYTHON, `RIG_TIMEOUT` 300 s) under `rig_lock`; writes `<stem>.joints.json` + `<stem>.weights.bin` (4 bone
  indices + 4 weights per vertex). The Mesh2Motion rig page's own Auto-rig button calls this same endpoint
  (`dist/bundle/create-*.js` calls `api/autorig`).
  Two post-processing steps ride along inside `rig_joints.py`: if `hands.npz` sits beside the GLB, `hand_rig.apply()`
  puts the finger joints on MANO's joints and MANO's own skin weights on the hand, fading into the prediction across
  the wrist (`rig_joints.py:151-158`, `hand_rig.py:1-8`); then `crotch_blend.blend()` smooths the leg/hip weights
  across the crotch seam so spreading legs don't tear it (`rig_joints.py:160-165`, `crotch_blend.py:1-9`).
- **Rigged GLB with animations** — `GET /api/rigged/<run>/<file>` → `rigged_glb()` (`server.py:547-558`), the same
  Node/headless-Chrome exporter the routes use; UI label "Rigged GLB, with animations (first time takes about a
  minute)" (`index.html:294`). Output: `out/<run>/rigged/<file>` — kept in a subfolder so the viewer's version list
  stays unchanged (`server.py:554`).
- **Mixamo library clips** — `POST /api/export-clips` → `export_clips()` (`server.py:561-575`): 1-50 clip ids, each
  must exist as `~/src/mixamo-clips/<id>.json`; builds the rigged GLB first, then `glb_clips.add_clips()` appends one
  animation per clip (a rotation channel per bone that exists as a node + a pelvis translation for root motion,
  `glb_clips.py:1-23,220-318`) → `rigged/<stem>-<10-hex-of-ids>.glb`. The clips folder is private:
  *"never commit or publish these"* (`server.py:47`).
- **OBJ for Mixamo's own auto-rigger** — `GET /api/obj/<run>/<file>` → `obj_zip()` (`server.py:527-544`): trimesh →
  `model.obj` + `model.mtl` + textures in `<file>.obj.zip`.
- The rig page is served by the app itself from `RIG_DIR` (`server.py:736-738`), which is why the exporter opens
  `http://localhost:8090/rig/create.html`.

### F. Objects tab (`media/` jobs on the same queue)

`POST /api/media/object` → `media.create_object()` → `media.object_commands()` (`app/media.py:182-303`), "same
commands as LTX Studio's `make3d()` / `make3d_mv()`":

- **One photo**: one `obj3d_worker.py --image input.png --engine hunyuan|trellis [--texturer supratex | --no-texture]`
  (Wan2GP venv, worker in `~/ltx-studio/swap`) → `media/<job>/model.glb`.
- **Several views**: `mv_shape_worker.py --front/--left/--back/--right --out work/shape.glb --save-cutouts`
  (Hunyuan venv, "Building the shape from … (Hunyuan3D-2mv)") then `obj3d_worker.py --mesh work/shape.glb
  --image work/cutouts/front.png --left --back --right` → "Painting it from every view (SUPRA-Tex)" →
  `model.glb`.
- No A-pose, no hands, no rig, no review. Runs share the app's single worker, so the GPU never runs two jobs at once
  (`server.py:373-382`). Real timing: `media/20261110-222042-explorer-test`, photo mode, `hunyuan` + SUPRA-Tex,
  **118.6 s** total.

### G. Wizard redraw — the pose step on its own (`POST /api/redraw`)

`redraw()` (`server.py:692-734`) is a run whose entire job is the pose step: the wizard's "No, redraw it in A-pose" and
"Make a ¾ view" questions. One picture (or a sheet) in, redrawn picture(s) out — no 3D, no review, no hands, so a step
of the wizard is one cheap GPU job the user can redo as often as they like.

- Request `{id, target, labels?, keep, name}`. `target ∈ apose_view | apose_four | threequarter`
  (`REDRAW_TARGETS`, `server.py:82`), each with its own `pose_views.py --layout` (`REDRAW_LAYOUT`, `server.py:83`):
  `view` = A-pose keeping the picture's own angle (flow b), `four` = a four-view A-pose sheet drawn from all the chosen
  views (flows a/f), `threequarter` = the single ¾ picture of **H** (flow c). `labels` may be left out entirely — the
  studio sends the labels its own analyze found, and with none the app uses `analysis.json`'s.
- Answer `{run, target, layout, view_yaw}` (`view_yaw` = 40 for `threequarter`, `null` otherwise). The run goes onto
  the same queue as any model run, so the VRAM gate, the single-worker rule and Cancel all work unchanged.
- Meta carries `pose_only: true`, `pose: "apose"`, `redraw_target`, a random seed, and `view_yaw` for `threequarter`
  (`server.py:727-731`). `process()` runs `pose_step()` and stops: `status="done"` with `pose_approved=True`, no
  review, because the wizard *is* the review — its "Use this" / "Redraw again" is the approval (`server.py:233-237`).
- Out: `views/<label>.png` cut-outs (`apose_four` also keeps `pose/four.png`, the whole sheet image).
  `describe_run()` reports `pose_only`, `redraw_target`, `posed` and `view_yaw` (`server.py:1181-1182`) so the studio
  can name the picture. `GET /runs/<run>/views/<file>.png` already serves the picture — no new route was needed.
- Refusals are wizard-worded: *"That redraw option isn't known."*, *"Keeping the picture's own angle redraws one
  picture, not a sheet. Choose the four-view sheet."*, plus `generate()`'s label checks.

### H. Pixal3D from one ¾-view A-pose picture — flow c, the candidate default

One picture showing the front and a side at once: Pixal3D builds the whole body in a single pass and nothing is
stitched across views, which is where the multi-view routes lose seams (PLAN.md, "Flow c, the candidate default"). The
picture is **made** by G (`target: threequarter`) and **modelled** by `generate()` with `pose: "drawn"`,
`view: "threequarter"`, `view_yaw: 40`, `posed: true` (rule 12).

1. **pose** — none. The wizard's picture *is* the run's `views/front.png`, at the angle the app asked for;
   `pose_targets: []` and `pose: "drawn"` mean nothing is ever redrawn a second time.
2. **shape** — `pixal3d_run.py shape views/front.png …`, then `solidify.py in … --face-front --yaw N`
   (`face_front_flags()`, `server.py:193-205`): the turn is the known angle (and `view_yaw + 180` for the native
   Pixal3D build, whose frame faces −Z, i.e. with `--flip`); with no angle recorded it falls back to measuring the
   shoulder line, as in D.
3. **paint_pbr, hands, rig** — exactly as in C and D: `solidify.py out` undoes the yaw so SUPRA-Tex paints in the
   picture's camera, `solidify.py back` applies it again, and the rig gets the front-facing model.

`pose_views.py --layout threequarter` (`pose_views.py:96-118`) draws the picture: the chosen views go in front-first,
at most three (front, one side, back), at 768×1024, and one full-body A-pose figure comes out turned `--yaw` degrees
to the character's left. The angle is asked for, not guessed — the app passes the same number to `solidify.py --yaw`,
which is why the ¾ picture's yaw is a constant the server owns (`THREEQUARTER_YAW = 40.0`, `server.py:84`) rather than
something measured afterwards (the ¾ "as drawn" Mewtwo stood ~30° off front until it was measured, §D). Test pictures
are in `/tmp/t16/threequarter/` (Goku sheet seeds `s37/s1042/s7b`, Mewtwo seeds `s37/s1042/s37b/s1042b`): the angle,
the A-pose and the framing came out right; the tail is still not faithful on the Mewtwo (§6).

## 3. Output files and the label each gets

`describe_run()` (`server.py:595-618`) lists `out/<run>/*.glb` with `VERSION_LABELS` (`server.py:77-81`); a rebuilt
file gets a cache-busting `?v=<mtime>`.

| File | Label | Written by |
| --- | --- | --- |
| `shape.glb` | Shape | A,B: `shape_mv.py`; C,D: `solidify.py in` (+ `hand_density` when hands land) |
| `textured_hybrid.glb` | Hybrid | A,B: `paint_mv.py --hybrid`; B-hands: repainted + `transfer_paint` + `paint_hands` |
| `textured_inferred.glb` | Inferred | A,B: `paint_mv.py` (no projection flag) |
| `textured.glb` | Projection | A,B: `paint_mv.py --project` |
| `textured_pbr.glb` | Pixal3D, PBR texture | C,D: SUPRA-Tex via `pixal3d_run.py texture` (then `paint_hands.py` if hands landed) |
| `rigged/<file>.glb` | (not listed as a version) — download format "Rigged GLB, with animations"; the studio shows it as **Rigged + animations** (`characters/api.py:314,364`) | `rigged_glb()` / `rig_export.mjs` |
| `rigged/<stem>-<hash>.glb` | — studio label **Rigged + N clips** (`api.py:342`) | `export_clips()` with Mixamo library clips |
| `hands.npz` | — | MANO hand joints/weights, read back by `rig_joints.py` → `hand_rig.py` and by `paint_hands.py --hands` |
| `hands/before_shape.glb`, `hands/before_textured_*.glb` | — (comparison copies, kept) | `replace_hands()` (multi-view route only) |
| `pixal3d/raw.glb`, `solid.glb`, `solid.json`, `before.joints.json`, `fit.json`, `density.json`, `mano.hands.npz` | — (kept) | C,D (`raw/solid/solid.json` always; `fit.json`/`density.json`/`mano.hands.npz` only when hands ran) |
| `<output>.json` (e.g. `textured_hybrid.json`) | — (drives the per-view IoU score in the UI) | `paint_mv.py:218-220` |
| `drift.json`, `drift.png` | — | A-pose multi-view runs only (`view_drift.py`) |
| `pose/four.png`, `pose/front.png`, `pose/*_input.png` | — | `pose_views.py` |
| `<stem>.joints.json`, `<stem>.weights.bin` | — | `rig_joints.py` (auto-rig cache; deleted when a model is rebuilt) |
| `<file>.obj.zip` | — | `obj_zip()` |

The studio shows these labels unchanged — it copies `version.label` verbatim and only adds
"Rigged + animations" / "Rigged + N clips" (`media-studio/modules/characters/api.py:286,296,314,342,364`).

Legacy labels that current code no longer writes — they exist for older runs' files still in `out/`
(`textured_stock.glb`, `textured_project.glb`, `textured_before_fix.glb`, `shape_4view.glb`, `shape_3view.glb`,
one copy of each): `Front reference only`, `Projection`, `Projection, old blend`, `Shape, 4 views`, `Shape, 3 views`.

Where SUPRA-Tex is used, and where the multi-view painter is:

| Route | Shape | Texture |
| --- | --- | --- |
| A, B | Hunyuan3D-2mv (`shape_mv.py`) | Hunyuan3D 2.1 Paint through WanGP (`paint_mv.py`), with `--references`/`--hybrid`/`--project` |
| C, D | Pixal3D (`pixal3d_run.py shape`) + `solidify.py` | **SUPRA-Tex** (`pixal3d_run.py texture`), pixel-aligned to the one picture |
| F (Objects) | Hunyuan3D-2mv (`mv_shape_worker.py`) or one-photo engine | engine's own painter (Hunyuan3D Paint / TRELLIS) **or SUPRA-Tex** |

## 4. Pipelines on other boxes

### 4.1 EM680 eGPU running this same app

`em680/start.sh`: identical code on `:8091`, RX 7600M XT (ROCm agent 1, `HSA_OVERRIDE_GFX_VERSION` unset), offline
model copies (`HF_HUB_OFFLINE=1`, `HY3DGEN_MODELS`/`U2NET_HOME` pointing at `~/turnaround/models`),
`TURNAROUND_MIN_FREE_VRAM_MIB=6500` instead of 8000 ("the card has 8 GiB; the shape step peaks at 5.7 GiB"),
`LD_LIBRARY_PATH` for pymeshlab's `libOpenGL.so.0`, and Wan2GP's ROCm venv used unchanged for the paint step.
Same routes A-F, same models; only the GPU stack, paths and the VRAM gate differ.

### 4.2 EM680 Mesh Studio — Pixal3D's native shape+texture pipeline

The saved page `media-studio/docs/reference/em680/mesh.html` is the studio's UI for it: "Mesh Studio — image →
textured GLB on the eGPU" (`:171`), one pasted/dropped image + a seed (`:177-188`), stages
`["Loading models", "Sparse structure", "Shape 512", "Shape 1024", "Texture", "GLB export"]` (`:267`) — i.e.
Pixal3D's own two-stage shape (512 then 1024) **and Pixal3D's own texture, in one run**. "A run takes about 10
minutes" (`:217`); per-stage `stage_times` and a `peak_vram_mb` per job are shown (`:584,606,618`) — the page contains
no numeric VRAM figures, so the ≈7 min / ≈7.3 GB figures I was given are **not confirmed by any file here (unsure)**.
Endpoints: `POST /api/jobs` (image + seed), `POST /api/jobs/<id>/cancel`, `DELETE /api/jobs/<id>`,
`GET /api/status`, `/api/jobs`, `/api/jobs/<id>/log` polled every 2 s, files at `/files/<id>.glb`, `.png`,
`.obj.zip?faces=N&tex=2048`, plus `POST /api/removebg` (BiRefNet, ISNet "quick mode … used while a job is running").
OBJ presets include "50k tris (Mixamo)". **No A-pose, no review, no hands, no rig anywhere in it.**
This is the shape+texture pair the turnaround app cannot do on this box: `pixal3d_run.py` has a `shape` and a
`texture` subcommand, and the texture one is SUPRA-Tex, not Pixal3D (`pixal3d_run.py:41-45`).
Port note: the app's own launcher comment says *"Mesh Studio is configured for 8090"* (`em680/start.sh:2`), and the
saved page uses relative URLs only — the `:8105` figure in the studio's task notes points at the old EM680 studios
that the media-studio cut-over stops (`media-studio` task notes: "stop its old hub + 8101-8106 studios … start
media-studio on 8090"). I found no file on this box binding Mesh Studio to 8105: **unsure, verify on EM680.**

### 4.3 media-studio Characters module — what it sends to this app

Base URL is `[services.turnaround].url = "http://127.0.0.1:8090"` (`media-studio/box.toml:49`, read at
`modules/characters/api.py:39-45`).

- `POST /api/analyze` — raw image bytes, no JSON (`api.py:75-77`). The wizard calls it through a studio `analyze` job
  and keeps the answer in the job's meta (`figures`, `count`, `has_front`, `labels`), so step 1 can say "One figure."
  or "A sheet with 4 views." and pre-fill the view labels.
- `POST /api/redraw` — **new (T16)**, `{id, target, labels?, keep, name}` (§2 G). The studio's `redraw` action runs it,
  imports the picture that comes out as an image asset, and records on it `posed: true`, `view`
  (`"threequarter"` for the ¾ target), `view_yaw`, `parent` (the picture it was drawn from) and `turnaround_target`;
  `from_sheet` later reads those back off the asset (`view_choice()`, `api.py:213-226`) so the model run carries the
  picture's own angle and never re-poses it. Its steps are `steps_for("redraw")` = Send picture → Queue run →
  **Draw A-pose** → Import (`api.py:417-418`) — one GPU step, no review, no shape/paint.
- `POST /api/generate` — `{id, labels, pose, engine, styles, name}`, plus `keep` only when set, plus `hands` **only
  when `pose in APOSES`** (`api.py:421-427`). It never sends `text` — the studio has no text-to-3D path.
- Label defaults come straight from `analysis.json`: `{file: label}`, `"skip"` unless the label is known, and
  *"This sheet has no Front view. Label one in the turnaround app, then run it there."* if none is front
  (`api.py:84-93`).
- **The forced A-pose rule is gone (T16).** It used to rewrite `pose="drawn"` to `"apose"` when fewer than 2 views were
  usable, so the app's "Mark at least two views." error was never seen from the studio. One picture "as drawn" is now a
  real route (flow d: Pixal3D straight from the picture), so the rule is only a log line
  (`api.py:679-682`: "one view, as drawn: Pixal3D builds the model straight from the picture").
- The wizard's keys are passed through as the asset recorded them (`api.py:688-695`): `posed`, `view`, `view_yaw`, and
  `hands` whenever `pose in APOSES` **or** `posed` — a wizard picture in an A-pose may get modelled hands even though
  its pose is `drawn`.
- `GET /api/runs` polled every 5 s, 3600 s timeout (`api.py:36,35,215,257-278`). At `status=="review"` the job pauses
  into a studio step *"Review A-pose"* that downloads the view PNGs and offers *approve* / *redo*
  (`api.py:221-246`); the continuation posts `{"run", "action"}` and, for redo, adds `targets: ["four"]` and `keep`
  (`api.py:391-407`) — no seed, so the app picks the random one (`server.py:520`).
- Stage names are mapped to studio steps: pose→"Draw A-pose", review→"Review A-pose", shape→"Shape",
  paint→"Paint", hand→"Hands", rig→"Rig" (`api.py:203-210`).
- **Auto-rig** = `GET /api/rigged/<run>/<file>` (900 s), saved as `rigged-<file>` with
  `label: "Rigged + animations"`, `rigged: True`, `version: "rigged/<file>"` (`api.py:354-372`).
  **export_clips** = `POST /api/export-clips {run, file, clips}` → `GET <answer.url>` → `clips-<basename>` with
  `label: "Rigged + N clips"` and the clip names looked up from `GET /mixamo-clips/index.json`
  (`api.py:322-351,120-130`). Rigged import is refused for versions labelled `Shape` (`api.py:302`) and for
  already-rigged assets (`api.py:146-147`).
- **Labels:** the studio copies the app's `version.label` verbatim (`api.py:286,296`) — "Hybrid", "Inferred",
  "Projection", "Pixal3D, PBR texture", "Shape" all come from `server.py:77-81`; the only studio-authored strings are
  *"Rigged + animations"* and *"Rigged + N clips"* (`api.py:314,342,364`). A tile is named `name · label`
  (`web/shell.js:747`).
- Studio UI forces the same rules the app has: with one view the engine select is pinned to Pixal3D and the style
  boxes are disabled (`ui.js:65-72`), the hands box is hidden for "As drawn" (`ui.js:69`); pose labels
  "A-pose (arms out, rigged)" / "A-pose but keep perspective (Pixal3D)" / "As drawn" (`ui.js:38-41`); hand sliders and
  defaults match `server.py:59` exactly (thickness 1.6 ∈ 1.0-2.0, wrist 1.0 ∈ 0.8-1.4, smooth 1.5 ∈ 0-3, fingers 5|4,
  `api.py:178-179`).

### 4.4 media-studio Objects module — Hunyuan3D-2 / TRELLIS + its own painter

`modules/objects/api.py`, workers run in place from `/home/vermont/ltx-studio/swap` (`box.toml:15`), 3600 s timeout:

- **One photo** (`from_image`, `api.py:110-120`): `Wan2GP venv obj3d_worker.py --image in.png --out model.glb
  --engine hunyuan|trellis [--no-texture | --texturer supratex]`. In the worker, `hunyuan` = WanGP
  `model_type "hunyuan3d_21_shape"` + the `hunyuan3d_paint` temporal upsampler (`texture_views 8_768`,
  `texture_size 2048`, `texture_max_faces 40000`, `texture_guidance 3.0`); `trellis` = `trellis2_shape` +
  `trellis2_texture` (1024 resolution, 2048 texture); BiRefNet background removal is automatic inside WanGP
  (`obj3d_worker.py:20-35,7`).
- **Views** (`from_views`, `api.py:121-137`): `Hunyuan venv mv_shape_worker.py --front/--left/--back/--right …
  --out work/shape.glb --save-cutouts work/cutouts [--fast]` — Hunyuan3D-2mv, subfolder
  `hunyuan3d-dit-v2-mv-turbo` when fast, `steps 5` fast / `50` otherwise, octree 380
  (`mv_shape_worker.py:70-77`) — then `Wan2GP venv obj3d_worker.py --mesh work/shape.glb --image
  work/cutouts/front.png --left/--back/--right …`, which is the **SUPRA-Tex multi-view path**
  (`supratex_mv.install()/set_views`, `custom_guide=mesh`, `max_faces` default 200 000, `texture_size 2048`,
  `obj3d_worker.py:78-88`; projection merge priority front→back→left→right, `supratex_mv.py:1-15,111-131`).
- **Retexture** (`api.py:106-109`): `obj3d_worker.py --mesh in.glb --image in.png --out model.glb` — SUPRA-Tex on an
  existing mesh, a mode the turnaround app does not expose.
- Stages are read from the worker's `[3d] STAGE` markers: "Loading models", "Reading the photo", "Building the mesh",
  "Starting the texturer", "Saving the model" (`obj3d_worker.py:112-134`); with texture off the bare shape is the
  result (`api.py:179-180`). UI: "Hunyuan3D 2.1 / TRELLIS.2", "Faithful to photo (SUPRA-Tex) / Model's own painter /
  None (grey shape, faster)", "Fast shape (turbo, 5 steps instead of 50 — rougher)". Timings are medians of past jobs
  (`studio/jobs.py:424-457`), not fixed constants. No `--seed` is passed (workers default `-1`).

**What's the same as the turnaround app's Objects tab (§2.F), what differs:** the app's `media.py:object_commands`
issues the same two workers with the same flags (`media.py:272-303`), same engines, same painters, no A-pose / hands /
rig / review on either side. The studio module adds retexture, exposes the fast/turbo shape, and shows per-stage
progress; the app's tab defaults to SUPRA-Tex for a photo. The rig is deliberately not in Objects:
*"The rig lives in the turnaround app"* (`media-studio/web/shell.js:906-912` → Characters' `autorig`).
Unsure: the studio module's docstring claims parity with `media.py`'s `object_commands`; I did not diff the two
command builders flag by flag.

## 5. Flowchart

```mermaid
flowchart TD
  IN[Request] --> KIND{Input}
  KIND -->|text| TX[pose forced to apose<br/>auto engine becomes pixal3d]
  KIND -->|one picture| ONE[analyze_sheet labels it front]
  KIND -->|sheet of figures| SHEET[analyze_sheet labels front left back right skip]

  TX -->|engine pixal3d| C[Route C Pixal3D front]
  TX -->|engine multiview| B[Route B multi-view A-pose]

  ONE -->|pose drawn| NO[Rejected: mark at least two views]
  ONE -->|pose apose_view| D[Route D Pixal3D keep perspective]
  ONE -->|auto engine| PIX[pixal3d because one view]
  ONE -->|engine multiview| B
  PIX --> C

  SHEET -->|pose drawn| A[Route A multi-view as drawn<br/>hands and rig skipped]
  SHEET -->|pose apose| B
  SHEET -->|pose apose_view| D

  A --> A1[shape_mv Hunyuan3D-2mv] --> A2[paint_mv per style<br/>hybrid inferred projection] --> DONE
  B --> B1[pose_views layout four] --> B2[matte_views] --> B3[view_drift] --> REV{Await review}
  REV -->|redraw whole canvas| B1
  REV -->|approve| B4[shape_mv] --> B5[paint_mv per style] --> B6{hands requested}
  B6 -->|no| RIG
  B6 -->|yes| B7[rig_joints + hands_template MANO + hand_check + hand_density<br/>then paint_mv transfer_paint paint_hands]
  B7 -->|check fails| B8[keep the drawn hands] --> RIG
  B7 --> RIG[rigged_glb via headless Chrome rig page]
  RIG -->|fails| DONE[done, rig_error noted]
  RIG -->|ok| DONE

  C --> C1[pose_views layout front] --> C2[matte_views] --> REVC{Await review}
  REVC -->|approve| C3[pixal3d_run shape] --> C4[solidify in] --> C6{hands requested}
  D --> D1[pose_views layout view<br/>camera does not move] --> D4[solidify in with face-front yaw] --> C6
  C6 -->|yes| C7[rig_joints + hands_template MANO + hand_check + hand_density<br/>before the texture]
  C7 -->|check fails| C8[keep the drawn hands]
  C7 --> C9[solidify out]
  C8 --> C9
  C6 -->|no| C9
  C9 --> C10[SUPRA-Tex texture pixel aligned] --> C11[solidify back] --> C12[paint_hands if hands landed] --> C13[rigged_glb] --> DONE
```

## 6. Known weak spots

- **SUPRA-Tex invents everything the one picture doesn't show** — the back and sides. The UI says so plainly
  ("The back and sides are invented", `index.html:185`), and `paint_mv.py:7-8` says the same for the stock painter
  ("Stock 2.1 Paint takes one reference image, so everything out of its view is invented"). Multi-view runs with a
  real back view (`--project`/`--hybrid`, route A/B) are the fix.
- **Sealing a Pixal3D mesh**: its overlapping shells and small gaps are not one closed surface, so `solidify.py:56-83`
  closes the grid at 2, 3, 4, 6 iterations until a filled inside appears. The comment records a three-quarter Mewtwo
  with a thin tail and 93 parts needing extra sealing, and why the yaw is applied after the union
  (`solidify.py:132-134`).
- **INT8 kernels**: Pixal3D's layers fail under WanGP's default CUTLASS INT8 kernels on this card; the private
  `int8_kernels="triton"` setting (`pixal3d_run.py:8-10,19-25`) is load-bearing. On a different GPU, re-check it.
- **The A-pose redraw drops parts** — tails in particular. `pose_views.py:79-81` records plain "redraw in A-pose"
  dropping Mewtwo's tail every time; the `view` layout adds "Keep every part of the character, such as a tail." and a
  negative prompt. The `front`/`four` prompts do **not** carry that keep-parts sentence, so a tail/cape/props can still
  be dropped there.
  - **The ¾ layout has not fixed it (2026-11-12).** `--layout threequarter` spells the tail out ("A tail grows from the
    small of the back and curves out into the open space beside the legs", `pose_views.py:110-113`) and its negative
    prompt lists `missing tail`. On the Mewtwo source (a long tail curving out beside the legs) the geometry, the angle
    and the A-pose come out right on every seed, and the tail still does not: seed 37 gives a stub at the neck, seed
    1042 a purple mass at the hip (the pictures are in `/tmp/t16/threequarter/`, §2 H). The Goku sheet — no tail —
    keeps everything, so the keep-parts wording is not the weak part; inventing a *large* part the views show is.
- **Hands on non-human characters**: turn hands off. `hand_check` (`server.py:290-305`) rejects 4-finger cartoons,
  mitten hands, arms touching the body, big loose scraps; `mewtwo-perspective-2` failed exactly this way
  ("part of the new mesh came loose"). The failure is safe (the drawn hands are kept) but it costs the ~2 minutes the
  hand steps take.
- **View drift makes four slightly different bodies**: the shape step crops, scales and centres each view independently
  (`view_drift.py:6-11`). The app measures drift for the review screen and lets you redraw, and
  `shape_mv.py:27-29` has a `--frame align|align-body|body` framing built for this — **the app never passes it**
  (see §7).
- **MANO licence**: the hand replacement is non-commercial research only (`mano_fit.py:3-4`, UI `index.html:200`).
- **MANO hands need `hand_rig.py`**: Make-It-Animatable's predicted finger joints land "a finger's width or more" off
  them, which is why `hands.npz` must sit beside the GLB at rig time (`hand_rig.py:1-8`).
- **A restart kills running jobs**: the queue lives in the process, so `prepare()` marks queued/running runs
  "The server restarted before this finished." (`server.py:635-644`).
- **VRAM gate**: a job raises before it starts if free VRAM < `MIN_FREE_VRAM_MIB` (8000 MiB here, 6500 on EM680) —
  the shape step peaks at 5.7 GiB (`server.py:62,160-163`).

## 7. Things in the code that looked inconsistent, dead, or version-dependent

1. **`shape_mv.py --frame align|align-body|body` is never used by the app.** `process()` calls
   `shape_mv.py views shape.glb` with no `--frame` (`server.py:197`), so `view_drift.aligned_frames()` and the
   body-centre framing (`shape_mv.py:42-54`, `view_drift.py:118-149`) are reachable only by hand. The app only
   *reports* drift.
2. **The `split` pose layout is unreachable from the app.** `POSE_LAYOUT = "four"` and Pixal3D uses `front`/`view`
   (`server.py:72,476`), and `review_pose()` collapses every target to `["four"]` for `four|front|view`
   (`server.py:517-518`) — so the whole `frontback`/`left`/`right` path in `pose_views.py:138-168` and its
   `matte_views.py:51-56` branch only run for old metas (`layout` defaults to `"split"` in `describe_run`,
   `server.py:615`). Old runs prove it used to be the default (`goku-app-test` pose 233 s, no `layout` in meta).
3. **`POSE_TARGETS` accepts `frontback,left,right,four`** (`server.py:69`) while the current generator always writes
   `pose_targets=["four"]` for A-pose runs (`server.py:475`).
4. **`STYLES` has no `pbr` key, yet meta carries `styles: ["pbr"]`** for Pixal3D runs (`server.py:450,485`). It works
   only because `process()` returns before the style loop for `engine == "pixal3d"` (`server.py:184-195`). The style
   lookups (`STYLES[style][0]` in `replace_hands()`, `server.py:315,335`) are unreachable for those runs today, so
   `styles: ["pbr"]` is a meta value that the multi-view code paths would `KeyError` on if the engine branch ever
   changed.
5. **`VERSION_LABELS` entries for files current code never writes**: `textured_project.glb`, `textured_before_fix.glb`,
   `textured_stock.glb`, `shape_4view.glb`, `shape_3view.glb` (`server.py:77-81`). One of each exists in `out/`, from
   older versions.
6. **`describe_run()` reads scores from `textured_hybrid.json`, `textured.json`, `textured_project.json` and `break`s
   on the first one that parses** (`server.py:604-610`) — `textured_inferred.json` (an `Inferred` run) is never read,
   so an Inferred-only run shows no per-view score.
7. **Older runs' `meta.json` are missing stages** the current code writes: `text-explorer` has no `paint_pbr` in
   `seconds` (though its `job.log` shows the solidify/SUPRA-Tex/paint_hands lines), `goku-four-app` has no `hands`
   key in `seconds` (though `hands/` is fully populated), `goku-app-test`/`goku-mano-hands` carry identical `seconds`
   blocks. Treat per-stage timings as valid only for runs whose code version recorded them.
8. **`--targets` is passed to `pose_views.py` even when the layout ignores it** (`server.py:169` passes
   `--targets=four`; `pose_views.py` only consults `targets` in the `split` branch, `pose_views.py:150-155`).
9. **`hands_template.py --source template`** (the Mesh2Motion CC0 hand, `hands_template.py:24,292-297`) is never used
   by the app: both callers pass `--source mano` (`server.py:254,321`). The template path is reachable from the CLI
   only.
10. **`pose_views.py --keep` is appended to a fixed KEEP sentence** (`pose_views.py:24-51`), but the `view` layout's
    prompt does not include the shared `pose` text, using a separate `view_pose` — so the two front layouts
    ("front" vs "view") describe the pose in slightly different words, which is deliberate per the comment
    (`pose_views.py:78-83`) but makes the two prompts diverge in more than the camera sentence.
11. **`analyze_sheet.py`'s `MIN_FIGURE_HEIGHT`/`separate_close_figures` heuristics and the CLIP thresholds
    (`analyze_sheet.py:32-34`) are calibrated on measured examples** recorded in the comments; a sheet outside those
    measurements gets `skip` labels and the user re-labels by hand.
12. **Unreferenced by the app:** `contact_sheet.py` and `shape_fit.py` (CLI tools only, no caller in `server.py`),
    `slice_sheet.py`'s `main()` (only its `clean_matte` is imported, by `analyze_sheet.py:19` and `matte_views.py:13`),
    and the `experiments/hands*` folders. `transfer_paint.py` *is* used, and always at its default `--samples 4 000 000`
    surface samples (`transfer_paint.py:34`) on every repaint.
13. **`rig_export.mjs` defaults to six animation names** (`Idle A,Walk,Run,Jump,Fighting Idle,Angry`,
    `rig_export.mjs:8`) and only ticks the ones the page offers, printing the missing ones — a rigged GLB can
    legitimately contain fewer animations than expected. `out/bearded-hands-test/job.log` shows exactly that
    (`animations Idle A, Walk, Fighting Idle, Angry | missing Run, Jump`) and six separate export calls for one
    model — the exporter is re-run whenever the model is newer than `rigged/<file>` (`server.py:556`).
14. **`server.py:294`**: `HAND_FACES = 150000` simplifies the whole body *before* the hands are evened out
    (`server.py:57`), while `solidify.py in` decimates Pixal3D's union at 400 000 faces (`solidify.py:113`) — the
    face budget for a hand-replaced model is therefore 150 000 on both routes, set in two different places.
15. **`media.py` and `server.py` each define their own `MIN_FREE_VRAM_MIB`, `STAGE_*` and meta helpers**
    (`media.py:73-74` vs `server.py:52-63`); `media.attach()` binds the shared `UserError` class
    (`media.py:79-82`, `server.py:98`), so the two VRAM gates are separate numbers with the same env name.
