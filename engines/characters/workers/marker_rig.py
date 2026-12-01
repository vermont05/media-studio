#!/usr/bin/env python
"""Rig a model from Mixamo-style markers: the user places chin, groin, elbows, wrists and knees on a front view; this
builds the 52-bone Mixamo-layout skeleton from them and skins it through the body's interior (geo_weights.py).

  marker_rig.py MODEL.glb MARKERS.json OUT.joints.json [--shape SHAPE.glb]

MARKERS.json: {"chin": [x, y], "groin": [x, y], "LeftElbow": [x, y], "RightElbow": ..., "LeftWrist", "RightWrist",
"LeftKnee", "RightKnee"} in the model's own x (Left = the character's left = +x, it faces +z) and y (up). Depth comes from
the model: the middle of the body along z at that point (the first solid the front ray passes through).
Writes OUT.joints.json and OUT with .weights.bin, the same files rig_joints.py writes, so the rig exporter and the clip
export use them unchanged. SHAPE.glb (a closed surface of the same character in the same frame, a run's shape.glb) is
what the weights travel through; without it the model itself is filled.
Run with ~/src/mia-env/bin/python.
"""
import argparse, json, os, subprocess, sys, tempfile
from pathlib import Path

import numpy as np
import trimesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
import geo_weights

BONES = ['Hips', 'Spine', 'Spine1', 'Spine2', 'Neck', 'Head',
         *[f"{side}{part}" for side in ("Left",) for part in ("Shoulder", "Arm", "ForeArm", "Hand")],
         *[f"LeftHand{f}{i}" for f in ("Thumb", "Index", "Middle", "Ring", "Pinky") for i in (1, 2, 3)],
         *[f"Right{part}" for part in ("Shoulder", "Arm", "ForeArm", "Hand")],
         *[f"RightHand{f}{i}" for f in ("Thumb", "Index", "Middle", "Ring", "Pinky") for i in (1, 2, 3)],
         'LeftUpLeg', 'LeftLeg', 'LeftFoot', 'LeftToeBase', 'RightUpLeg', 'RightLeg', 'RightFoot', 'RightToeBase']
REQUIRED = ("chin", "groin", "LeftElbow", "RightElbow", "LeftWrist", "RightWrist", "LeftKnee", "RightKnee")


class Depth:
    """The middle of the body along z at (x, y): entry and exit of the first solid a ray from the front meets."""
    def __init__(self, mesh):
        self.mesh = mesh
        self.top = mesh.bounds[1, 2] + 1.0

    def __call__(self, x, y):
        hits, _, _ = self.mesh.ray.intersects_location([[x, y, self.top]], [[0, 0, -1]], multiple_hits=True)
        z = np.sort(hits[:, 2])[::-1] if len(hits) else []
        if len(z) >= 2:
            return float((z[0] + z[1]) / 2)
        # missed (a marker placed just off the surface): the depth of the nearest surface points
        d = np.hypot(self.mesh.vertices[:, 0] - x, self.mesh.vertices[:, 1] - y)
        near = self.mesh.vertices[np.argsort(d)[:200]]
        return float(near[:, 2].mean())


def section_z(mesh, x, y, height):
    """The middle of the torso front-to-back at height y, near x: half a body-thickness behind the front surface. The
    thickness is what the cross-section shows, capped at 18 % of the height, so a tail (or a cape) running back from the
    body can't pull the joint out behind it."""
    V = np.asarray(mesh.vertices)
    band = V[(np.abs(V[:, 1] - y) < 0.02 * height) & (np.abs(V[:, 0] - x) < 0.08 * height)]
    if len(band) < 20:
        band = V[np.abs(V[:, 1] - y) < 0.05 * height]
    if not len(band):
        return 0.0
    front, back = np.percentile(band[:, 2], [97, 3])
    return float(front - min(front - back, 0.18 * height) / 2)


def find_foot(mesh, knee, height, floor, other_knee):
    """The foot under a knee, from the model: the surface in the bottom 9 % of the height that lies nearer this knee than
    the other (horizontally). The ankle sits above the foot's heel end, the toe at its far end."""
    V = np.asarray(mesh.vertices)
    low = V[V[:, 1] < floor + 0.09 * height]
    flat = lambda a: a[:, [0, 2]] if a.ndim == 2 else a[[0, 2]]
    mine = low[np.linalg.norm(flat(low) - flat(knee), axis=1) < np.linalg.norm(flat(low) - flat(other_knee), axis=1)]
    mine = mine[np.linalg.norm(flat(mine) - flat(knee), axis=1) < 0.3 * height]
    if len(mine) < 50:   # no clear foot: straight below the knee, toes forward
        ankle = np.array([knee[0], floor + 0.05 * height, knee[2]])
        toe = ankle + np.array([0, -0.03 * height, 0.08 * height])
        return ankle, toe, toe + np.array([0, 0, 0.05 * height])
    centre = np.median(mine, axis=0)
    # heel end = the end nearest the knee's drop line, toe end = the far end, along the foot's long axis
    xz = flat(mine) - flat(centre)
    axis = np.linalg.eigh(np.cov(xz.T))[1][:, -1]
    along = xz @ axis
    if abs(np.percentile(along, 95) - (flat(knee) - flat(centre)) @ axis) < abs(np.percentile(along, 5) - (flat(knee) - flat(centre)) @ axis):
        axis, along = -axis, -along
    # The rig always stands the character facing +Z, so toes point forward. The knee rule above can flip a foot when the
    # knee sits forward of the ankle (a knee marker placed high on a bent or baggy leg, toes pointed down): a foot whose
    # long axis runs front-to-back must then still end in front. A foot turned mostly sideways keeps the knee rule.
    if abs(axis[1]) > 0.5 and axis[1] < 0:
        axis, along = -axis, -along
    heel = flat(centre) + axis * np.percentile(along, 15)
    tip = flat(centre) + axis * np.percentile(along, 97)
    ball = flat(centre) + axis * np.percentile(along, 70)
    ankle = np.array([heel[0] * 0.5 + knee[0] * 0.5 * 0 + heel[0] * 0.5, floor + 0.07 * height, heel[1]])
    toe = np.array([ball[0], floor + 0.025 * height, ball[1]])
    return ankle, toe, np.array([tip[0], floor + 0.02 * height, tip[1]])


def build(markers, mesh):
    for key in REQUIRED:
        if key not in markers:
            raise SystemExit(f"missing marker {key}")
    depth = Depth(mesh)
    P = lambda xy: np.array([xy[0], xy[1], depth(xy[0], xy[1])])
    lo, hi = mesh.bounds
    height = hi[1] - lo[1]
    floor = lo[1]
    chin, groin = np.array(markers["chin"], float), np.array(markers["groin"], float)
    torso = chin[1] - groin[1]
    joints = {}

    def bone(name, head, tail):
        joints[name] = {"head": np.asarray(head, float).tolist(), "tail": np.asarray(tail, float).tolist()}

    # The spine runs up the middle of the body: x from the groin to the middle of the chest (between the chin and the
    # elbows' midpoint: a head turned in a 3/4 drawing puts the chin off-centre), z from the body's cross-section at each
    # height (a ray at the groin passes through the thighs' bulge, not the pelvis).
    elbow_mid = (np.array(markers["LeftElbow"], float)[0] + np.array(markers["RightElbow"], float)[0]) / 2
    neck_x = (chin[0] + elbow_mid) / 2
    hips = np.array([groin[0], groin[1] + 0.10 * torso, 0.0]); hips[2] = section_z(mesh, hips[0], hips[1], height)
    neck = np.array([neck_x, chin[1] - 0.14 * torso, 0.0]); neck[2] = section_z(mesh, neck[0], neck[1], height)
    chain = [hips + (neck - hips) * t for t in (0.0, 0.25, 0.5, 0.75)]
    # One depth for the whole column, hips to head: the clips rotate every bone to the reference skeleton's upright
    # pose, so any front-back zig-zag between these joints comes back as a pitch (a head hanging forward).
    depths = [section_z(mesh, joint[0], joint[1], height) for joint in chain] + [neck[2]]
    column = float(np.median(depths))
    # ...and around that column, the front-back profile of the reference skeleton the clips were made for (Mesh2Motion's
    # human: pelvis and neck base a little behind the chest joints, the neck bone leaning ~28 degrees forward to the
    # head pivot). Offsets are fractions of the hips-to-neck height.
    span = float(neck[1] - hips[1])
    for joint, offset in zip(chain + [neck], (-0.069, -0.021, 0.007, 0.0, -0.071)):
        joint[2] = column + offset * span
    for name, a, b in zip(("Hips", "Spine", "Spine1", "Spine2"), chain, chain[1:] + [neck]):
        bone(name, a, b)
    head_y = chin[1] - 0.02 * torso
    head_base = np.array([neck_x, head_y, neck[2] + 0.53 * (head_y - neck[1])])
    head_top = np.array([neck_x, hi[1], head_base[2] + 0.086 * (hi[1] - head_y)])
    bone("Neck", neck, head_base)
    bone("Head", head_base, head_top)

    for side in ("Left", "Right"):
        elbow, wrist = P(markers[f"{side}Elbow"]), P(markers[f"{side}Wrist"])
        forearm = wrist - elbow
        # the shoulder joint: a third of the way from the neck out to the elbow, a little above the neck — where the arm
        # leaves the torso (not "an upper arm as long as the forearm" back from the elbow: on a short-armed character that
        # lands in the middle of the chest, and the whole chest then swings with the arm)
        shoulder = neck + (elbow - neck) * 0.32
        shoulder[1] = max(shoulder[1], neck[1] + 0.03 * torso)
        shoulder[2] = depth(shoulder[0], shoulder[1])
        # the collarbone as the reference has it: from just off the centre at the front of the chest, back and slightly
        # up to the shoulder joint
        reach_x = abs(shoulder[0] - neck[0])
        clavicle = np.array([neck[0] + 0.12 * (shoulder[0] - neck[0]), shoulder[1] - 0.135 * reach_x, shoulder[2] + 0.83 * 0.88 * reach_x])
        bone(f"{side}Shoulder", clavicle, shoulder)
        bone(f"{side}Arm", shoulder, elbow)
        bone(f"{side}ForeArm", elbow, wrist)
        length = np.linalg.norm(forearm)
        d = forearm / max(length, 1e-9)
        hand = 0.45 * length                             # wrist to fingertips
        bone(f"{side}Hand", wrist, wrist + d * hand * 0.45)
        # fingers fanned across the hand, in the plane facing the camera
        across = np.cross(d, [0, 0, 1.0])
        if np.linalg.norm(across) < 1e-6:
            across = np.array([1.0, 0, 0])
        across /= np.linalg.norm(across)
        base = wrist + d * hand * 0.45
        for k, finger in enumerate(("Index", "Middle", "Ring", "Pinky")):
            start = base + across * hand * (0.18 - 0.12 * k)
            seg = d * hand * 0.55 / 3
            for i in (1, 2, 3):
                bone(f"{side}Hand{finger}{i}", start + seg * (i - 1), start + seg * i)
        thumb0 = wrist + d * hand * 0.15 + across * hand * 0.25 + np.array([0, 0, 0.02 * height])
        tseg = (d * 0.6 + across * 0.4) * hand * 0.45 / 3
        for i in (1, 2, 3):
            bone(f"{side}HandThumb{i}", thumb0 + tseg * (i - 1), thumb0 + tseg * i)

        knee = P(markers[f"{side}Knee"])
        hip = P([groin[0] + 0.6 * (knee[0] - groin[0]), groin[1] + 0.03 * torso])
        ankle, toe, toe_end = find_foot(mesh, knee, height, floor, other_knee=P(markers[f"{'Right' if side == 'Left' else 'Left'}Knee"]))
        bone(f"{side}UpLeg", hip, knee)
        bone(f"{side}Leg", knee, ankle)
        bone(f"{side}Foot", ankle, toe)
        bone(f"{side}ToeBase", toe, toe_end)
    return joints


BLENDER_PYTHON = Path(os.environ.get("TURNAROUND_BLENDER_PYTHON", Path.home() / "rig-blender/.venv/bin/python"))


def bone_heat(surface, joints):
    """Blender's automatic weights for these joints on the closed surface (bone_heat.py, in Blender's own Python), or
    None when Blender isn't installed (the geodesic weights are used then)."""
    if not BLENDER_PYTHON.exists():
        print("bone heat: Blender's python not found, using geodesic weights", flush=True)
        return None
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        np.savez(tmp / "surface.npz", vertices=np.asarray(surface.vertices), faces=np.asarray(surface.faces))
        (tmp / "joints.json").write_text(json.dumps({"bones": BONES, "joints": joints}))
        done = subprocess.run([str(BLENDER_PYTHON), "-I", str(Path(__file__).resolve().parent / "bone_heat.py"),
                               str(tmp / "surface.npz"), str(tmp / "joints.json"), str(tmp / "heat.npz")],
                              capture_output=True, text=True, timeout=900)
        if done.returncode != 0 or not (tmp / "heat.npz").exists():
            print("bone heat failed, using geodesic weights:", (done.stderr or done.stdout)[-400:], flush=True)
            return None
        print("bone heat", done.stdout.strip().splitlines()[-1], flush=True)
        data = np.load(tmp / "heat.npz")
        return {key: data[key] for key in ("vertices", "faces", "weights")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model"); ap.add_argument("markers"); ap.add_argument("out")
    ap.add_argument("--shape", default=None)
    ap.add_argument("--guide", default=None, help="a learned rig's weights for this model (rig_joints.py's .bin): caps the upper arms' reach into the torso")
    a = ap.parse_args()
    model = trimesh.load(a.model, force="mesh", process=False)
    V = np.asarray(model.vertices)
    shape = trimesh.load(a.shape, force="mesh") if a.shape and Path(a.shape).is_file() else None
    markers = json.loads(Path(a.markers).read_text())
    joints = build(markers, shape if shape is not None else model)
    surface = shape if shape is not None else model
    heat = bone_heat(surface, joints)
    guide = geo_weights.read_guide(a.guide, BONES, len(V)) if a.guide else None
    bones, weights = geo_weights.compute(V, surface, BONES, joints, heat=heat, faces=np.asarray(model.faces), guide=guide)
    # Face the front. The rig page and every clip assume the character looks down +z; a model kept in its drawing's 3/4
    # view stands turned, and bone rotations then act about axes that far off. The turn is measured from the markers'
    # own 3D positions (left minus right, elbows and knees) and applied to the joints here; the caller turns the model
    # and its closed shape by the same yaw_degrees (weights don't change under a turn).
    lateral = np.zeros(3)
    for part in ("Arm", "Leg"):   # tails of the upper arm / thigh = the elbow / knee joints
        v = np.array(joints[f"Left{part if part == 'Arm' else 'UpLeg'}"]["tail"]) - np.array(joints[f"Right{part if part == 'Arm' else 'UpLeg'}"]["tail"])
        v[1] = 0
        lateral += v / max(np.linalg.norm(v), 1e-9)
    yaw = float(np.degrees(np.arctan2(lateral[2], lateral[0])))
    if abs(yaw) < 4:
        yaw = 0.0
    t = np.radians(yaw)
    R = np.array([[np.cos(t), 0, np.sin(t)], [0, 1, 0], [-np.sin(t), 0, np.cos(t)]])
    joints = {name: {end: (R @ np.array(j[end])).tolist() for end in ("head", "tail")} for name, j in joints.items()}
    Vt = V @ R.T
    depth = Depth(surface)
    markers = {key: (R @ np.array([xy[0], xy[1], depth(xy[0], xy[1])]))[:2].tolist() for key, xy in markers.items() if key in REQUIRED}
    print(json.dumps({"yaw_degrees": round(yaw, 1)}), flush=True)
    out = Path(a.out)
    geo_weights.write(out.with_suffix(".weights.bin"), bones, weights)
    out.write_text(json.dumps({"bbox": [Vt.min(0).tolist(), Vt.max(0).tolist()], "yaw_degrees": yaw, "bones": BONES,
                               "vertices": len(V), "joints": joints, "source": "markers",
                               "markers": markers}))
    top = np.bincount(bones[:, 0], minlength=len(BONES))
    print(json.dumps({"vertices": len(V), "rig": "markers", "top_bones": {BONES[i]: int(top[i]) for i in np.argsort(-top)[:8]}}))


if __name__ == "__main__":
    main()
