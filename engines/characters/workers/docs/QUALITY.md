# Model quality: one stage, every model, regression-checked

The user (2026-11-13): "we need to platformize these cleanup steps.. can't have to keep asking you to clean this up."

## The stage: `model_qa.py`
Every model goes through it twice; the app calls it, nobody runs it by hand.
- **After the build** (`model_qa.py build MODEL`): automatic fixes first, then checks.
  - Fixes: drop floating fragments (`drop_floaters.py`: pieces clear of the body by > 0.5 % of the height; Pixal3D
    scatters them around thin outstretched limbs), add normals if missing (Toon/Clay/Normals go black without them).
  - Hard checks (fail the build): whole (no holes), no floaters left, normals present. Info: piece count.
- **After the rig** (`model_qa.py rig MODEL RIGGED JOINTS`):
  - Hard: the rigged model is as whole as the model (no new holes, nothing split off; `mesh_check.py`).
  - Soft (warnings): facing the front (within 5 degrees), feet level (soles within 0.6 % of the height).
- Results: `<model>.qa.json` next to the model ("build" and "rig" sections: fixed, checks, warnings), returned with the
  run by `/api/runs` as `qa`, shown in the studio.

Fixes that need the skeleton's markers run in the rig step itself, before the skeleton is built: the turn to face the
front (measured), `level_feet` (a sole 0.6-6 % above the other: that lower leg stretched to the floor).

## When a new defect turns up
1. Add a fix or a check to `model_qa.py` (or the rig step), never a one-off repair of the one model.
2. Add the character that showed it to `REFERENCE` in `qa_regression.py` if no reference body covers it.
3. Run `~/src/mia-env/bin/python qa_regression.py` (about 75 s): every reference character through the stage, the
   marker rig and the poser; it fails when any pose gets more than 10 % more over-stretched edges or p99.9 + 0.5.
4. If the change is meant to move the numbers, look at the reference characters animating (Angry, Walk,
   Fighting_Idle, clip 0271), then `qa_regression.py --update`.

## Reference characters (qa_baseline.json)
goku-fused-fists (fists drawn into the hips), goku-apose, peach-gown (ball gown, gloves), mr-incredible (broad,
short-armed), mewtwo-tail (tail touching the floor).

## Lessons that made the rules
- Weight rules tuned by eye on one body (Goku) hurt another (Peach): every rig change goes through the regression.
- Removing triangles to separate a fused fist punched holes and split the hand off: the rig must never change the
  surface (hard check).
- A soft matte became see-through limbs (holes) in Pixal3D: cut-outs are made solid.
- Redraw prompts: palms down, thumbs forward (the Mixamo rest pose the clips assume).
