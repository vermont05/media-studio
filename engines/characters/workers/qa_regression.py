#!/usr/bin/env python
"""Regression check for the model pipeline: run it before and after any change to building, cleanup or rigging.

    ~/src/mia-env/bin/python qa_regression.py            # compare with qa_baseline.json; exit 1 on a regression
    ~/src/mia-env/bin/python qa_regression.py --update   # accept the current numbers as the new baseline

For every reference character (REFERENCE below: different bodies on purpose — fused fists, a ball gown, a broad
superhero, a tailed creature) it works on copies, never the runs themselves:
  1. the model quality stage (model_qa.py build) on a copy of the model: it must pass and fix nothing new;
  2. the marker rig with the current code (marker_rig.py, the run's own markers and learned guide);
  3. the poser (tools/poser.py): arms up / down / forward and a walk with arms; edges stretched past 2x and the 99.9th
     percentile stretch, per pose.
A character regresses when a pose gets more than 10 % more over-stretched edges or its p99.9 grows by more than 0.5.
Numbers alone miss some defects (a fused fist's tear), so also film the reference characters after a rig change.
"""
import os
import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
RIG_PY = Path(os.environ.get("TURNAROUND_RIG_PYTHON", Path.home() / "src/mia-env/bin/python"))
HY_PY = Path(os.environ.get("TURNAROUND_SHAPE_PYTHON", Path.home() / "Hunyuan3D-2/.venv/bin/python"))
BASELINE = ROOT / "qa_baseline.json"
REFERENCE = {
    "goku-fused-fists": "sheet-20261113-130224",
    "goku-apose": "sheet-20261113-184359",
    "peach-gown": "sheet-20261113-155547",
    "mr-incredible": "sheet-20261112-140424",
    "mewtwo-tail": "sheet-20261111-193351",
}
POSES = ("armsup", "armsdown", "armsfwd", "walkarms")
OVER_TOLERANCE, P999_TOLERANCE = 1.10, 0.5


def measure(name, run):
    src = OUT / run
    work = Path(tempfile.mkdtemp(prefix=f"qa-{name}-"))
    try:
        model = work / "textured_pbr.glb"
        shutil.copyfile(src / "textured_pbr.glb", model)
        qa = subprocess.run([str(HY_PY), str(ROOT / "model_qa.py"), "build", str(model)], capture_output=True, text=True)
        report = json.loads((work / "textured_pbr.qa.json").read_text()).get("build", {}) if (work / "textured_pbr.qa.json").exists() else {}
        result = {"qa_ok": qa.returncode == 0, "qa_fixed": report.get("fixed", []), "poses": {}}
        joints = work / "rig.joints.json"
        command = [str(RIG_PY), str(ROOT / "marker_rig.py"), str(model), str(src / "textured_pbr.markers.json"), str(joints),
                   "--shape", str(src / "rigwork/textured_pbr.solid.glb")]
        guide = src / "rigwork/textured_pbr.predicted.joints.bin"
        if guide.is_file():
            command += ["--guide", str(guide)]
        rig = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
        if rig.returncode != 0:
            result["rig_error"] = (rig.stderr or rig.stdout).strip().splitlines()[-1:]
            return name, result
        for pose in POSES:
            posed = subprocess.run([str(RIG_PY), str(ROOT / "tools/poser.py"), str(model), str(joints),
                                    str(joints.with_suffix(".weights.bin")), "--pose", pose], capture_output=True, text=True)
            line = next((l for l in posed.stdout.splitlines() if l.startswith("{")), None)
            if line:
                a = json.loads(line)["all"]
                result["poses"][pose] = {"over2": a["over2"], "p999": round(a["p999"], 3)}
        return name, result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    update = "--update" in sys.argv
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(pool.map(lambda item: measure(*item), REFERENCE.items()))
    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    failed = []
    for name, now in results.items():
        before = baseline.get(name, {})
        notes = []
        if not now.get("qa_ok"):
            notes.append("quality stage FAILED")
        if now.get("qa_fixed") and not before.get("qa_fixed"):
            notes.append(f"quality stage had to fix: {now['qa_fixed']}")
        if now.get("rig_error"):
            notes.append(f"rig failed: {now['rig_error']}")
        for pose, value in now.get("poses", {}).items():
            old = before.get("poses", {}).get(pose)
            if old and (value["over2"] > old["over2"] * OVER_TOLERANCE or value["p999"] > old["p999"] + P999_TOLERANCE):
                notes.append(f"{pose}: over-stretched {old['over2']} -> {value['over2']}, p99.9 {old['p999']} -> {value['p999']}")
        status = "REGRESSED" if notes and before else ("new" if not before else "ok")
        if notes and before:
            failed.append(name)
        poses = "  ".join(f"{p} {v['over2']}/{v['p999']}" for p, v in now.get("poses", {}).items())
        print(f"{status:9s} {name:18s} {poses}" + ("".join(f"\n            - {n}" for n in notes)))
    if update:
        BASELINE.write_text(json.dumps(results, indent=1))
        print(f"baseline written: {BASELINE}")
        return 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
