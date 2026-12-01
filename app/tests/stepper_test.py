#!/usr/bin/env python3
"""The stepper's step-state derivation (studio/lineage.py step_state) — the whole T19 model in one
pure function: a creation's steps come from its assets and its running jobs, never from a second store.

Covers the five cases the task names — picture only / mesh / rigged / a running job / out of date —
plus the .GLB upload (no Picture step), the humanoid answer riding on the mesh, and the engine note.

Run from the repo root:  python3 tests/stepper_test.py
(no server, no GPU, no data dir: plain dicts, the same shape db rows carry.)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import lineage  # noqa: E402

PASS, FAIL = [], []


def check(name, condition, detail=""):
    PASS.append(name) if condition else FAIL.append(f"{name} {detail}")


def asset(asset_id, kind, created, **fields):
    return {"id": asset_id, "kind": kind, "created": created, "prompt": fields.pop("prompt", asset_id),
            "params": dict(fields.pop("params", {})), "meta": dict(fields.pop("meta", {}))}


def states(answer):
    return [step["state"] for step in answer["steps"]]


# ---------------------------------------------------------------- picture only

only = lineage.step_state([asset("p1", "image", 100)])
check("picture: opens at Picture", only["open"] == 2, only["open"])
check("picture: Start+Picture done, rest greyed", states(only) == ["done", "done", "todo", "todo", "todo"], states(only))
check("picture: badge and stop", only["badge"] == "Picture" and only["stopped"] == "Picture ready", only)
check("picture: nothing busy", only["busy"] is None)

# ---------------------------------------------------------------- mesh (made from the picture)

made = lineage.step_state([
    asset("p1", "image", 100, meta={"view": "threequarter"}),
    asset("m1", "mesh", 200, params={"engine": "auto", "humanoid": True}, meta={"engine": "pixal3d"}),
])
check("mesh: opens at Model", made["open"] == 3, made["open"])
check("mesh: three steps done", states(made) == ["done", "done", "done", "todo", "todo"], states(made))
check("mesh: Static mesh + engine", made["badge"] == "Static mesh" and made["engine"] == "Pixal3D", made["engine"])
check("mesh: humanoid answer rides from the mesh params", made["humanoid"] is True, made["humanoid"])
check("mesh: summary names the picture and the engine", "¾ view" in made["steps"][2]["summary"]
      and "Pixal3D" in made["steps"][2]["summary"], made["steps"][2]["summary"])

# ---------------------------------------------------------------- rigged

rigged = lineage.step_state([
    asset("p1", "image", 100),
    asset("m1", "mesh", 200, params={"humanoid": True}, meta={"engine": "pixal3d"}),
    asset("r1", "mesh", 300, params={"action": "autorig"}, meta={"rigged": True, "engine": "pixal3d"}),
])
check("rigged: opens at Animate", rigged["open"] == 5, rigged["open"])
check("rigged: all five done", states(rigged) == ["done"] * 5, states(rigged))
check("rigged: Rigged character, stopped at Rigged & animated",
      rigged["badge"] == "Rigged character" and rigged["stopped"] == "Rigged & animated", rigged["badge"])

# ---------------------------------------------------------------- a running job works inside its step

busy = lineage.step_state(
    [asset("p1", "image", 100)],
    [{"id": "job-9", "action": "from_sheet", "status": "running", "created": 150,
      "params": {"inputs": ["p1"]}, "outputs": []}])
check("job: the Model step works", busy["steps"][2]["state"] == "working"
      and busy["steps"][2]["job"] == "job-9", busy["steps"][2])
check("job: the stepper opens on the working step", busy["open"] == 3 and busy["busy"]["job"] == "job-9", busy["busy"])
check("job: leaving and returning sees it (a done job clears the state)",
      lineage.step_state([asset("p1", "image", 100), asset("m1", "mesh", 200)],
                         [{"id": "job-9", "action": "from_sheet", "status": "done", "created": 150,
                           "params": {"inputs": ["p1"]}, "outputs": ["m1"]}])["steps"][2]["state"] == "done")
check("job: a rig job works inside Animate",
      lineage.step_state([asset("m1", "mesh", 200, params={"humanoid": True})],
                         [{"id": "job-11", "action": "autorig", "status": "running", "created": 300,
                           "params": {"inputs": ["m1"]}, "outputs": []}])["steps"][4]["state"] == "working")

# ---------------------------------------------------------------- out of date: kept, not deleted

older = lineage.step_state([
    asset("p1", "image", 100),
    asset("m1", "mesh", 200, params={"humanoid": True}, meta={"engine": "pixal3d"}),
    asset("r1", "mesh", 300, params={"action": "autorig"}, meta={"rigged": True, "engine": "pixal3d"}),
    asset("p2", "image", 400, params={"labels": {"front.png": "front", "left.png": "left",
                                                 "back.png": "back", "right.png": "right"}}),
])
check("out of date: Model, Rig and Animate are marked, the mesh is still the current mesh",
      states(older) == ["done", "done", "out", "out", "out"], states(older))
check("out of date: the kept results still stand as the furthest (nothing was deleted)",
      older["badge"] == "Rigged character" and older["current"]["mesh"] == "r1" and older["furthest"] == 5,
      older["current"])
check("out of date: the Picture summary carries the sheet",
      "4-view sheet" in older["steps"][1]["summary"], older["steps"][1]["summary"])
check("out of date: the card opens at the furthest; the page opens at the step you edited",
      older["open"] == 5, older["open"])

# ---------------------------------------------------------------- the .GLB upload: no Picture step

uploaded = lineage.step_state([asset("u1", "mesh", 100, meta={})])
check("upload: Picture is na, Model is done", states(uploaded) == ["done", "na", "done", "todo", "todo"], states(uploaded))
check("upload: no humanoid answer yet (the stepper asks once)", uploaded["humanoid"] is None)
check("upload: engine reads Uploaded", uploaded["engine"] == "Uploaded", uploaded["engine"])

# ---------------------------------------------------------------- a job on a foreign asset is not this creation's busy

quiet = lineage.step_state([asset("p1", "image", 100)],
                           [{"id": "job-x", "action": "generate", "status": "running", "created": 90,
                             "params": {"inputs": []}, "outputs": ["elsewhere"]}])
check("job: one that touches nothing here leaves the stepper quiet",
      quiet["busy"] is None and quiet["open"] == 2, quiet["busy"])

print(f"{len(PASS)} checks passed", end="")
if FAIL:
    print(f", {len(FAIL)} FAILED:")
    for line in FAIL:
        print("  ✗", line)
    sys.exit(1)
print()
