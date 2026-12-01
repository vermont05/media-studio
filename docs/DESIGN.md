# Studio design notes

How every tab should feel. Mesh was the first tab redesigned this way (T18 top tabs, T19 stepper, 2026-11-12);
Video and the others follow. Read this before any UI task and say in the task which rules it applies.

## Why
The user: "all the buttons dangle all around, it is freaking confusing." Forms with every option visible at once,
job lists off to the side, and libraries full of in-between files made the studio hard to use. The fix is fewer
things on screen at a time, a clear next action, and the result as the thing you keep.

## Rules

### Layout
- **Tabs across the top, like EM680** (T18): Chat | Library | Voice | Music | Image | Video | Swap | Mesh. No left
  column; screen width is precious. Tab order and visibility are data (module.json), so a box with fewer modules shows
  fewer tabs.
- **One tab per kind of output, not per engine or method.** Characters and Objects were one thing (a mesh), so they
  became one Mesh tab. The engine is chosen by the flow, not by the user picking a tab.
- **Demo and Scenes have no tab.** Their code and routes stay.
- Works at 390 px wide with no horizontal page scroll.

### Steps instead of forms
- **A vertical stepper, one step open at a time** (reference: `~/strata-claude/tasks/t19-ref/`, the Gemini prototype
  the user liked). Finished steps collapse to one line with ✓, a short summary ("4-view sheet · A-pose → Hunyuan MV")
  and Edit. Steps not reached yet are greyed one-liners.
- **Nothing is pre-selected.** Options are tiles; picking one reveals only what that option needs.
- **One primary button per step**, bottom right. Its label says what will happen ("Next: Make 3D", "Redraw"). It stays
  disabled until the step has what it needs. Everything else is a quiet secondary link.
- **Pressing Next shows that something is happening.** The next step opens straight into its working state: progress,
  elapsed time, the job's last log line, Cancel. Jobs live inside their step, not in a separate list.
- **Only offer what fits.** Work out the picture (or input) first, then show only the choices that make sense for it.
  The flow picks the engine and says which in one line.
- **Iterating stays in its step.** A redraw or retry lands as a new version in the same step, with a strip of earlier
  versions.
- **Going back never loses work.** Editing an earlier step marks later results "out of date"; nothing is deleted.
- **Optional steps only run when the user picks them** (2026-11-13). Making a model never rigs it; rigging
  happens only from the Rig step. The user: "i never wanted it rigged in the first place."
- **Detection never blocks** (T21). Auto-detection runs in the background as an "Autodetect" answer; every
  question, option and the primary button work before it lands. It fills only answers the user hasn't set, and a
  failed detection shows its error and Retry, never an endless spinner.
- **Detection with an override.** When the app guesses (humanoid, A-pose, number of views), show the guess and let the
  user flip it.
- **Advanced stays reachable** as one link at the bottom, so nothing that works today is lost.
- The stepper is one shared shell component (`Shell.stepper`), not rebuilt per tab.

### Outputs over inputs
- **A collection of outputs is first class; a library of inputs is not.** Each tab shows its creations as cards
  (current thumbnail, name, kind badge, where it stopped).
- **Clicking a result opens its preview; the flow opens only from Edit** (T22). A card click shows the creation's
  current model — rigged: the player (clips, Mixamo library, Show bones, Export/Download); unrigged: the big 3D
  viewer with Download — with the name, badge, age and the actions **Edit** (opens the stepper at the furthest
  step), **Rig it** (only for an unrigged humanoid, at the Rig step) and Close. The Preview is a shared piece
  (`Shell.preview3d`), the same body the Library's asset detail uses. Done / Finish land on it.
- **A quiet Look row sits under every preview** (T23): lighting presets (Studio, Soft, Sunset, Rim, Flat) with
  one slider to turn the light around the model; background swatches (studio grey, white, black, a gradient,
  transparent-checker) with Floor grid and Shadow on/off; material filters (Normal, **Toon** with an outline,
  Clay, Wireframe, Normals — Normal restores the model's own materials exactly, and they work on rigged,
  animating models); and **Snapshot**, which keeps the current view as a picture asset made from the model.
  The chosen look is remembered per viewer (localStorage), not per model; phones fold the row into one
  "Look…" button. It lives in the shared component, so the player and the plain viewer get it alike.
- **The current model is everywhere the newest non-draft mesh** (mesh.js `liveMeshes`, lineage.py `step_state`):
  a creation whose rigged version is a draft previews the unrigged one.
- Uploads, redraws, rejected seeds and superseded versions are versions inside a creation (T17 drafts), hidden by
  default. A small "Recent inputs" popover in step 1 lets you reuse an input.
- Only the starting input, the input the final result was made from, and the current result matter.

### General
- Every fix and pattern goes into shared code and works for every model, body and tab (see the no-one-offs rule).
- Check new UI by clicking through it (Playwright), at desktop and phone width.

## Tab status
| Tab | Status |
| --- | --- |
| Mesh | T18 (top tabs, Characters + Objects merged), T19 (five-step stepper: Start → Picture → Model → Rig → Animate), T21 (detection runs as an Autodetect answer; a failed job shows its error and Retry in its step), T22 (a card click opens the creation's Preview at `#m/mesh/preview/<root>`; the flow opens only from Edit), T23 (the Look row under the preview: lighting presets + light direction, backgrounds, grid/shadow, toon/clay/wireframe/normals filters, Snapshot; remembered per viewer) |
| Video, Image, Voice, Music, Swap, Chat | not redesigned yet; apply these rules when they are |

## Mesh flow (T19), as the worked example
1. **Start:** paste/upload a picture or type a description. ("Have a .GLB?" skips to step 3.)
2. **Picture:** "What is this picture?" (one figure / a sheet / a ¾ view / **Autodetect**), "This is", "It stands
   in", answered at once; the read runs in the background and fills only what is unset. Single → multi-view or ¾;
   sheet → ¾; humanoid not in A-pose → A-pose redraw. Nothing picked → Next: Make 3D (single or ¾ → Pixal3D,
   sheet → Hunyuan MV).
3. **Model:** humanoid check. Not humanoid → Finish. Humanoid → Next: Rig, or Finish without rigging.
4. **Rig:** Automatic, or Place points (Mixamo-style markers inside the step).
5. **Animate:** player, searchable clips, Export. Done → the creation's Preview (T22); Close there → the collection.

## How to hand UI work to Strata
- Split a tab redesign into small tasks that each take well under an hour and end with something the user can see:
  e.g. (1) stepper shell + first steps, (2) the remaining steps, (3) reopening / out-of-date / edge cases. T19 did all
  of Mesh in one task: ~2,500 lines, 1,500+ tool calls, hours of test loops before anything was visible.
- **Tests per task: only the tests for that slice**, e.g. `tests/e2e/run_all.py stepper preview` (run_all now runs
  4 tests at once and takes name filters). **Never the full suite inside a task**: I run the full suite once per
  batch of tasks (parallel, a few minutes). The user: "we can't afford to rerun pipelines every time; 3 hour
  turnaround times is not acceptable."
- **Stop instead of looping:** if the same check fails twice after a fix attempt, stop and report what fails and
  why, rather than re-running again and again.
