#!/usr/bin/env python
"""The model quality stage: every model goes through it after it is built and after it is rigged.

    python model_qa.py build MODEL.glb
    python model_qa.py rig MODEL.glb RIGGED.glb JOINTS.json

Each stage first applies the automatic fixes, then runs the checks, and writes what it did and found into
MODEL.qa.json (the "build" and "rig" sections), which the app reports with the run. A failed HARD check exits 1 (the
step fails with the reason); a failed soft check is recorded as a warning.

This is the one place cleanup and checks live: when a new kind of defect turns up, it becomes a fix or a check here
(and a case in tests/model_qa_regression.py), not a one-off repair of one model.

build  fixes: drop floating fragments (drop_floaters.py); give the model normals if it has none.
       checks: whole (no holes) [hard]; no floaters left [hard]; has normals [hard]; piece count (info).
rig    checks: the rigged model as whole as the model (no new holes, nothing split off) [hard];
       facing the front (the skeleton's left-right axis within FACING_DEGREES of +X) [soft];
       feet level (both soles within FEET_LEVEL of the height of each other) [soft].
"""
import json
import sys
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
import drop_floaters   # noqa: E402
import mesh_check      # noqa: E402

FACING_DEGREES = 5.0
FEET_LEVEL = 0.006   # of the height (app/server.py level_feet fixes 0.6-6 % before rigging)


def report_path(model):
    return Path(model).with_suffix(".qa.json")


def save(model, section, data):
    path = report_path(model)
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError):
        report = {}
    report[section] = data
    path.write_text(json.dumps(report, indent=1))


def check(name, ok, detail, hard):
    return {"name": name, "ok": bool(ok), "detail": detail, "hard": hard}


def file_has_normals(model):
    doc, _ = mesh_check.read_glb(model)
    return all("NORMAL" in prim["attributes"] for mesh in doc.get("meshes", []) for prim in mesh["primitives"])


def build(model):
    fixed = []
    floaters = drop_floaters.main(model)
    if floaters.get("floaters"):
        fixed.append(f"dropped {floaters['floaters']} floating fragments ({floaters['triangles_dropped']} triangles)")
    if not file_has_normals(model):
        scene = trimesh.load(model, process=False)
        meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
        trimesh.Scene(meshes).export(model, include_normals=True)
        fixed.append("added normals")
    shape = mesh_check.check(model)
    left = drop_floaters.count(model)
    checks = [check("whole", shape["open_edges"] == 0, f"{shape['holes']} holes, {shape['open_edges']} open edges", True),
              check("no floaters", left == 0, f"{left} floating fragments", True),
              check("normals", file_has_normals(model), "normals in the file", True),
              check("pieces", True, f"{shape['pieces']} pieces (small parts touching the body are kept)", False)]
    return finish(model, "build", fixed, checks, shape)


def rig(model, rigged, joints_path):
    source, result = mesh_check.check(model), mesh_check.check(rigged)
    joints = json.loads(Path(joints_path).read_text())
    J = joints.get("joints", {})
    checks = [check("whole after rigging",
                    result["open_edges"] <= source["open_edges"] and result["pieces"] <= source["pieces"],
                    f"{result['holes'] - source['holes']} new holes, {result['pieces'] - source['pieces']} pieces split off", True)]
    lateral = np.zeros(3)
    for left, right in (("LeftArm", "RightArm"), ("LeftUpLeg", "RightUpLeg")):
        if left in J and right in J:
            v = np.array(J[left]["head"], float) - np.array(J[right]["head"], float); v[1] = 0
            lateral += v / max(np.linalg.norm(v), 1e-9)
    yaw = float(np.degrees(np.arctan2(lateral[2], lateral[0]))) if lateral.any() else 0.0
    checks.append(check("facing the front", abs(yaw) <= FACING_DEGREES, f"turned {yaw:+.1f} degrees", False))
    scene = trimesh.load(model, process=False)
    meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
    V = np.concatenate([np.asarray(m.vertices) for m in meshes])
    height = float(np.ptp(V[:, 1]))
    soles = {}
    for side in ("Left", "Right"):
        if f"{side}Foot" in J:
            foot = np.array(J[f"{side}Foot"]["head"], float)
            near = np.linalg.norm(V[:, [0, 2]] - foot[[0, 2]], axis=1) < 0.06 * height
            if near.any():
                soles[side] = float(V[near, 1].min())
    if len(soles) == 2:
        gap = abs(soles["Left"] - soles["Right"]) / max(height, 1e-9)
        checks.append(check("feet level", gap <= FEET_LEVEL, f"soles {gap * 100:.2f}% of the height apart", False))
    return finish(model, "rig", [], checks, result)


def finish(model, section, fixed, checks, shape):
    data = {"fixed": fixed, "checks": checks, "shape": shape,
            "ok": all(c["ok"] for c in checks if c["hard"]),
            "warnings": [f"{c['name']}: {c['detail']}" for c in checks if not c["ok"] and not c["hard"]]}
    save(model, section, data)
    print(f"model_qa {section}: " + json.dumps({"fixed": fixed, "failed": [c["name"] for c in checks if not c["ok"]]}))
    if not data["ok"]:
        sys.exit("model_qa: " + "; ".join(f"{c['name']} failed ({c['detail']})" for c in checks if c["hard"] and not c["ok"]))
    return data


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "build":
        build(sys.argv[2])
    elif len(sys.argv) == 5 and sys.argv[1] == "rig":
        rig(sys.argv[2], sys.argv[3], sys.argv[4])
    else:
        sys.exit(__doc__)
