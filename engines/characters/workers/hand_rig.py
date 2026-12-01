"""Rig replaced hands from the hand model itself instead of from prediction.

When hands_template.py --source mano replaces a character's hands, it saves the placed MANO hands' joints, fingertips and
MANO's own skin weights beside its output (*.hands.npz). Make-It-Animatable's predicted finger joints land a finger's
width or more off such hands, so a finger's bone can sit between two fingers and the skin hangs off the wrong bone. This
puts every finger joint on MANO's joint, and gives the hand's surface MANO's weights (each vertex takes them from the
nearest MANO vertices), fading into the predicted weights across the wrist.
"""
import numpy as np
from scipy.spatial import cKDTree

SIDES = ("Left", "Right")
FADE = 0.25   # the weights fade from predicted to MANO's over this fraction of wrist-to-knuckle length, past the wrist


def hand_patch(vertices, faces, wrist, knuckle):
    """The connected surface past the wrist that holds the knuckles (vertices joined by position across UV seams)."""
    import trimesh
    axis = (knuckle - wrist) / np.linalg.norm(knuckle - wrist); length = np.linalg.norm(knuckle - wrist)
    centre = vertices[faces].mean(axis=1)
    keep = ((centre - wrist) @ axis > -0.05 * length) & (np.linalg.norm(centre - wrist, axis=1) < 4 * length)
    idx = np.where(keep)[0]
    _, same = np.unique(np.round(vertices / (1e-3 * length)).astype(np.int64), axis=0, return_inverse=True)
    adj = trimesh.Trimesh(np.zeros((same.max() + 1, 3)), same.reshape(-1)[faces], process=False).face_adjacency
    adj = adj[keep[adj[:, 0]] & keep[adj[:, 1]]]
    parts = trimesh.graph.connected_components(adj, nodes=idx, min_len=1)
    seed = idx[np.argmin(np.linalg.norm(centre[idx] - knuckle, axis=1))]
    part = next(p for p in parts if seed in set(p))
    out = np.zeros(len(vertices), bool); out[faces[part].ravel()] = True
    return out


def apply(npz_path, joints, bones, vertices, faces, weights):
    """joints: {name: {"head", "tail"}} (updated in place). bones: bone names in weight order. weights: (V, len(bones))
    dense predicted weights. Returns the new dense weights and a short report."""
    d = np.load(npz_path)
    names = [str(b) for b in d["bones"]]
    report = {}
    weights = weights.copy()
    for side in SIDES:
        J = d[f"{side}_joints"]; tips = d[f"{side}_tips"]
        before = {n: np.array(joints[f"{side}{n}"]["head"]) for n in names}
        # Joints: each finger's three joints, with the tail of the last one at the fingertip.
        for f, tip in zip(("Thumb", "Index", "Middle", "Ring", "Pinky"), tips):
            chain = [names.index(f"Hand{f}{k}") for k in (1, 2, 3)]
            for k, i in enumerate(chain):
                tail = J[chain[k + 1]] if k < 2 else tip
                joints[f"{side}Hand{f}{k + 1}"] = {"head": J[i].tolist(), "tail": np.asarray(tail).tolist()}
        joints[f"{side}Hand"]["tail"] = J[names.index("HandMiddle1")].tolist()
        moved = [float(np.linalg.norm(before[n] - J[names.index(n)])) for n in names[1:]]
        # Weights: MANO's, from the nearest MANO vertices, on the hand's own surface.
        wrist = np.array(joints[f"{side}Hand"]["head"]); knuckle = J[names.index("HandMiddle1")]
        patch = hand_patch(vertices, faces, wrist, knuckle)
        dist, near = cKDTree(d[f"{side}_vertices"]).query(vertices[patch], k=4)
        inv = 1.0 / np.maximum(dist, 1e-6); inv /= inv.sum(1, keepdims=True)
        mano_w = np.einsum("vk,vkj->vj", inv, d[f"{side}_weights"][near])               # (n, 16)
        dense = np.zeros((patch.sum(), len(bones)), np.float32)
        four = f"{side}_fingers" in d and int(d[f"{side}_fingers"]) == 4
        for j, n in enumerate(names):
            if four and n.startswith("HandPinky"):
                n = "Hand"                                    # no little finger: what followed it follows the hand
            dense[:, bones.index(f"{side}{n}")] += mano_w[:, j]
        axis = (knuckle - wrist) / np.linalg.norm(knuckle - wrist)
        t = (vertices[patch] - wrist) @ axis / np.linalg.norm(knuckle - wrist)
        b = np.clip(t / FADE, 0, 1); b = (b * b * (3 - 2 * b))[:, None]
        weights[patch] = (1 - b) * weights[patch] + b * dense
        report[side] = dict(vertices=int(patch.sum()), joints_moved_mean=round(float(np.mean(moved)), 4),
                            joints_moved_max=round(float(np.max(moved)), 4))
    return weights, report
