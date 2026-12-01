# Plan (written 2026-11-12)

## Generation flows

Six flows. Three use the multi-view renderer (Hunyuan3D-2mv shape + multi-view paint), and three use Pixal3D (one
picture in, textured model out).

| # | Input | Pose step | 3D engine | Today | Route in PIPELINES.md |
| --- | --- | --- | --- | --- | --- |
| a | one picture | redraw as a 3–4-view A-pose sheet | multi-view | exists (engine "multiview", pose "apose"); missing views are invented by Qwen | B |
| b | one picture | A-pose, keep its perspective | Pixal3D | exists (pose "apose_view") | D |
| c | 3–4-view sheet | **one ¾-view A-pose picture drawn from all the views** | Pixal3D | **built 2026-11-12** — wizard step 2 → `POST /api/redraw {target:"threequarter"}` → `pose_views.py --layout threequarter --yaw=40`, then `pose:"drawn"`, `view:"threequarter"`, `view_yaw:40` | **H** (+ **G** for the redraw) |
| d | one picture | none, as drawn | Pixal3D | exists (studio "As drawn" with one picture goes straight to Pixal3D) | C without pose |
| e | 3–4-view sheet | none, as drawn | multi-view | exists (pose "drawn") | A |
| f | 3–4-view sheet | redraw all views in A-pose | multi-view | exists (pose "apose") | B |

### Flow c, the candidate default
Why: one ¾ picture shows the front and the side together, so Pixal3D builds the whole body in one pass and nothing is
stitched across views. The multi-view routes join four separately drawn views, and that is where seams and drift
show up.

Today `apose_view` on a sheet only reads `front.png` and keeps *its* perspective, which is straight on. To build c:
1. **Pose step:** a new `pose_views.py --layout threequarter`. It feeds Qwen Image Edit every labelled view, front plus
   sides plus back as references, and asks for one figure in A-pose turned a fixed amount (say 35–45°) from front.
   Test how reliably Qwen holds the angle and the details when it is given several references at once.
   **Done 2026-11-12:** front first, at most 3 references (front, one side, back), `--yaw` 40. The angle and the A-pose
   hold on every seed tried; a large part the views show (the Mewtwo's tail) does not — PIPELINES §6.
2. **Known yaw:** we asked for the angle, so pass it to `solidify.py --face-front`, or keep the marker-based yaw
   check, rather than guessing it afterwards. The ¾ "as drawn" model stood about 30° off front until it was measured.
   **Done:** the server owns `THREEQUARTER_YAW = 40.0` and passes the same number both ways — `pose_views.py --yaw` on
   the drawing, `solidify.py in --face-front --yaw` (and `+180` for the native build's −Z frame) on the model;
   `face_front_flags()` falls back to measuring when no angle is recorded.
3. **Back of the model:** Pixal3D never sees the back view, so it invents the back of the model, texture included.
   Check whether that is acceptable, or project the sheet's back view onto the model afterwards (texture-editing topic).
4. **Compare:** for the same sheet, compare c against f (multi-view A-pose) on shape, texture and seams, and against
   rig quality on the marker rig.
5. **Wire up:** add a "¾ view (Pixal3D)" choice for sheets in the studio Characters UI, its `steps_for()` list, and
   the PIPELINES.md decision table. **Done:** it is the wizard's step 2 (and step 0 can ask for a ¾ picture from the
   image module), the `redraw` action + `steps_for('redraw')`, and PIPELINES §1 rule 12 with routes G and H.

## The wizard (T16, built 2026-11-12)
The user wants the flows as a short series of questions, not one form:
0. Generate a picture (one front picture, a ¾ view, or a sheet) or paste one.
1. Is it in A-pose? If not, redraw it in A-pose.
2. Once it is in A-pose and not already ¾: make a ¾ view first (the default), or generate as it is.
3. Generate: one picture goes to Pixal3D and a sheet goes to the multi-view renderer, each with its texture choice
   (the multi-view Projection style included).

Every redraw is saved as an image asset, so Back never loses work, and the old form stays under "All options".
Eventually each step should explain why one choice or the other. The user believes the ¾ view will be best for most
symmetric characters.

**Where it stands (2026-11-12, T16).** All four steps are built in `modules/characters/ui.js`, the redraw runs on the
app's new `POST /api/redraw` (PIPELINES §G), and flow c works end to end (§H): a wizard ¾ picture is modelled by
Pixal3D as drawn, at the angle it was drawn at, and is never re-posed a second time. The ¾ prompt was run on the GPU
(Goku sheet + a Mewtwo, several seeds, `/tmp/t16/threequarter/`): the angle, the A-pose and the framing hold; the
Mewtwo's tail does not, on any seed. `tests/e2e/test_wizard.py` walks the whole wizard (23 steps) and
`tests/redraw_test.py` unit-tests `/api/redraw` and the pose-only run.
Still open: **flow c has not been compared to flow f on a model** (no Pixal3D runs were made — items 3 and 4 above
are untouched), and each step's "why this choice" text. (Note for the reader: step 0's "a ¾ view" asks the studio's
image module to *draw* a character in ¾ view, which need not be an A-pose; step 2's ¾ view is the app's pose redraw of
an accepted A-pose picture. The two are different things with the same words.)

## Later topics (not started)
- **Better texture editing:** paint or fix areas of the model's texture, and project a drawn view, such as the sheet's
  back, onto the model.
- **Better decimation:** lower face counts that keep the shape and texture, for rigging, web and game export.
  Native Pixal3D outputs about 1M faces.
- **Real Mixamo animation names:** map the downloaded Mixamo clips to their real names, such as "Angry", "Walking"
  and so on, in the clip library. Mixamo clips stay private; never commit or publish them.

- **Library clean-up (getting untenable):** the user says most generated pictures are really temp files. Only the
  **starting picture** and the **final picture the model was made from** matter. Mesh states (unrigged, rigged,
  re-rigged, turned) are not worth separate tiles either: "honestly nobody would care the difference".
  Approved 2026-11-12; built as Strata T17 (tasks/t17-library-drafts.md), which starts after T16:
  - **One library card per character:** start picture → final picture → the current model. The rigged model replaces
    the unrigged one. Older versions sit in a "history" drawer on the card, not as tiles.
  - **Drafts:** every in-between picture (wizard redraws, rejected seeds, pose-review images) and every superseded mesh
    is tagged a draft. Drafts are hidden from the library by default and moved to `data/trash/` after N days unless
    kept ("Keep" pins one).
  - **Fix existing clutter:** a one-off pass that groups today's assets by their turnaround run or `parent` and
    tucks the rest into drafts. It moves files, never deletes them.
  - **T16 note:** the wizard saves each redraw as an image asset (meta `parent`), so it adds to the clutter until
    this lands. Redraws should be tagged drafts, and only the picture actually sent to Generate counts as "final".

## Open items carried over
- Smooth sculpted pits, like the tail-base pit on the ¾ "as drawn" Mewtwo, automatically (offered, not built).
- A faint seam at Mewtwo's hip.
- Re-rig the user's EM680 upload with markers after turning it 180°.
- Test the rig on a wider set of Mixamo clips.
- T15: framing of the marker page's Side and Back views (running).
