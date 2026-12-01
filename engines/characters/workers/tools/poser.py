#!/usr/bin/env python -I
"""LBS poser: pose a GLB with its rig_joints.py joints + weights, report edge stretch.

usage: poser.py in.glb joints.json weights.bin --pose walk|crouch|armsdown|none --out posed.glb [--report report.json]
"""
import argparse, json, sys
import numpy as np
import trimesh

PREFIX = ""

def children_of():
    FINGERS = ("Thumb", "Index", "Middle", "Ring", "Pinky")
    tree = {"Hips": ["Spine", "LeftUpLeg", "RightUpLeg"], "Spine": ["Spine1"], "Spine1": ["Spine2"], "Spine2": ["Neck", "LeftShoulder", "RightShoulder"], "Neck": ["Head"]}
    for side in ("Left", "Right"):
        tree[f"{side}Shoulder"] = [f"{side}Arm"]
        tree[f"{side}Arm"] = [f"{side}ForeArm"]
        tree[f"{side}ForeArm"] = [f"{side}Hand"]
        tree[f"{side}Hand"] = [f"{side}Hand{finger}1" for finger in FINGERS]
        for finger in FINGERS:
            tree[f"{side}Hand{finger}1"] = [f"{side}Hand{finger}2"]
            tree[f"{side}Hand{finger}2"] = [f"{side}Hand{finger}3"]
        tree[f"{side}UpLeg"] = [f"{side}Leg"]
        tree[f"{side}Leg"] = [f"{side}Foot"]
        tree[f"{side}Foot"] = [f"{side}ToeBase"]
    return tree

def load_rig(glb, joints_path, wbin, verbose=True):
    mesh = trimesh.load(glb, force="mesh", process=False)
    V = np.asarray(mesh.vertices, dtype=np.float64)
    F = np.asarray(mesh.faces, dtype=np.int64)
    j = json.load(open(joints_path))
    names = j["bones"]
    heads = {n: np.array(j["joints"][n]["head"], dtype=np.float64) for n in names}
    tails = {n: np.array(j["joints"][n]["tail"], dtype=np.float64) for n in names}
    data = np.frombuffer(open(wbin, "rb").read(), dtype=np.uint8).reshape(-1, 8)
    idx = data[:, :4].astype(np.int64)
    w = data[:, 4:].astype(np.float64) / 255.0
    dense = np.zeros((len(V), len(names)))
    np.add.at(dense, (np.arange(len(V))[:, None].repeat(4, 1), idx), w)
    dense /= np.maximum(dense.sum(1, keepdims=True), 1e-9)  # bin stores /255 rounded; renormalise so rest pose is exact
    return mesh, V, F, names, heads, tails, dense

def hips_frame(heads, names):
    """Same construction as MIA's get_hips_transform: origin Hips, normal->+Z (face front), right->left ->+X."""
    h = heads["Hips"]; ru = heads["RightUpLeg"]; lu = heads["LeftUpLeg"]
    normal = np.cross(ru - h, lu - h)
    z = normal / np.linalg.norm(normal)
    x = lu - ru
    x = x - (x @ z) * z
    x /= np.linalg.norm(x)
    y = np.cross(z, x)
    R = np.stack([x, y, z])          # rows = frame axes; v_frame = (v - h) @ R.T
    return h, R

def rot_about(axis, angle_rad):
    a = axis / np.linalg.norm(axis); c, s = np.cos(angle_rad), np.sin(angle_rad)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + s * K + (1 - c) * K @ K

def fk(names, heads, local_rot):
    """local_rot: {bone: (axis(3,), angle)}. Returns {bone: 4x4 global transform} (world/bind frame)."""
    tree = children_of()
    G = {}
    order = ["Hips"]
    for b in order:
        pass
    def compose(bone, parent_G):
        p = heads[bone]
        if bone in local_rot:
            axis, ang = local_rot[bone]
            Rm = rot_about(axis, ang)
            piv = parent_G[:3, :3] @ p + parent_G[:3, 3]
            M = np.eye(4)
            M[:3, :3] = Rm
            M[:3, 3] = piv - Rm @ piv
            G[bone] = M @ parent_G
        else:
            G[bone] = parent_G
        for child in tree.get(bone, []):
            compose(child, G[bone])
    compose("Hips", np.eye(4))
    return G

def skin(V, dense, names, G):
    P = np.concatenate([V, np.ones((len(V), 1))], 1)
    out = np.zeros_like(V)
    for bi, name in enumerate(names):
        w = dense[:, bi]
        hit = w > 0
        if not hit.any():
            continue
        M = G[name]
        out[hit] += w[hit, None] * (P[hit] @ M.T)[:, :3]
    return out

def edges_of(F):
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    e = np.unique(np.sort(e, axis=1), axis=0)
    return e[e[:, 0] != e[:, 1]]

def stretch(V0, V1, e, mask, minlen=1e-5):
    """stretch ratios of edges whose both ends are in mask"""
    a, b = e[:, 0], e[:, 1]
    d0all = np.linalg.norm(V0[a] - V0[b], axis=1)
    sel = mask[a] & mask[b] & (d0all > minlen)
    ee = e[sel]
    d0 = np.linalg.norm(V0[ee[:, 0]] - V0[ee[:, 1]], axis=1)
    d1 = np.linalg.norm(V1[ee[:, 0]] - V1[ee[:, 1]], axis=1)
    r = d1 / np.maximum(d0, 1e-9)
    return r

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("glb"); ap.add_argument("joints"); ap.add_argument("wbin")
    ap.add_argument("--pose", default="none")
    ap.add_argument("--out", default=None)
    ap.add_argument("--tailmask", default=None, help="npz with mask= tail vertex mask for measurement")
    ap.add_argument("--report", default=None)
    a = ap.parse_args()
    mesh, V, F, names, heads, tails, dense = load_rig(a.glb, a.joints, a.wbin)
    origin, R = hips_frame(heads, names)
    side = R[0]      # hip side axis (right->left)
    front = R[2]
    ang = np.radians
    local = {}
    if a.pose == "walk":
        local = {"LeftUpLeg": (side, ang(35)), "RightUpLeg": (side, ang(-35)),
                 "LeftLeg": (side, ang(30)), "RightLeg": (side, ang(30))}
    elif a.pose == "crouch":
        local = {"LeftUpLeg": (side, ang(45)), "RightUpLeg": (side, ang(-45)),
                 "LeftLeg": (side, ang(60)), "RightLeg": (side, ang(60)),
                 "Spine": (side, ang(10)), "Spine1": (side, ang(10)), "Spine2": (side, ang(10))}
    elif a.pose == "armsdown":
        local = {"LeftArm": (front, ang(-45)), "RightArm": (front, ang(45)),
                 "LeftForeArm": (front, ang(-25)), "RightForeArm": (front, ang(25))}
    elif a.pose == "walkarms":
        local = {"LeftUpLeg": (side, ang(35)), "RightUpLeg": (side, ang(-35)),
                 "LeftLeg": (side, ang(30)), "RightLeg": (side, ang(30)),
                 "LeftArm": (front, ang(-45)), "RightArm": (front, ang(45)),
                 "LeftForeArm": (front, ang(-25)), "RightForeArm": (front, ang(25))}
    elif a.pose == "armsup":
        local = {"LeftArm": (front, ang(100)), "RightArm": (front, ang(-100))}
    elif a.pose == "overhead":
        local = {"LeftArm": (front, ang(125)), "RightArm": (front, ang(-125)),
                 "LeftShoulder": (front, ang(20)), "RightShoulder": (front, ang(-20))}
    elif a.pose == "armsfwd":
        local = {"LeftArm": (side, ang(-80)), "RightArm": (side, ang(-80))}
    elif a.pose != "none":
        raise SystemExit("unknown pose")
    G = fk(names, heads, local)
    V1 = skin(V, dense, names, G)
    e = edges_of(F)
    rep = {"pose": a.pose, "verts": len(V)}
    leg = np.array([n.endswith(("UpLeg", "Leg", "Foot", "ToeBase")) for n in names])
    legw = dense[:, leg].sum(1)
    arm = np.array([n.endswith(("Arm", "ForeArm", "Hand")) for n in names])
    armw = dense[:, arm].sum(1)
    tailmask = np.load(a.tailmask)["mask"].astype(bool) if a.tailmask else np.zeros(len(V), bool)
    for label, m in [("legs", (legw > 0.9) & ~tailmask), ("arms", armw > 0.9)]:
        r = stretch(V, V1, e, m)
        rep[label] = {"edges": int(len(r)), "mean": float(r.mean()) if len(r) else None, "max": float(r.max()) if len(r) else None,
                      "p99": float(np.percentile(r, 99)) if len(r) else None}
    if a.tailmask:
        mask = np.load(a.tailmask)["mask"].astype(bool)
        r = stretch(V, V1, e, mask)
        rep["tail"] = {"edges": int(len(r)), "mean": float(r.mean()) if len(r) else None, "max": float(r.max()) if len(r) else None,
                       "p99": float(np.percentile(r, 99)) if len(r) else None}
        rep["tail_verts"] = int(mask.sum())
    # whole mesh
    rall = stretch(V, V1, e, np.ones(len(V), bool))
    rep["all"] = {"mean": float(rall.mean()), "max": float(rall.max()), "p999": float(np.percentile(rall, 99.9)), "over2": int((rall > 2).sum()), "over1_5": int((rall > 1.5).sum())}
    print(json.dumps(rep))
    if a.report:
        json.dump(rep, open(a.report, "w"))
    if a.out:
        posed = mesh.copy()
        posed.vertices = V1
        posed.export(a.out)
        print("wrote", a.out, flush=True)

if __name__ == "__main__":
    main()
