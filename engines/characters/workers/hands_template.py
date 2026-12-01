#!/usr/bin/env python
"""Give a generated character proper hands: pose a template hand onto its predicted joints and merge it into the body.

Usage: hands_template.py BODY.glb JOINTS.json OUT.glb [--template model.glb] [--pitch 0.003] [--faces 150000]
Run with ~/src/mia-env/bin/python. JOINTS.json is rig_joints.py's output for the same mesh (Mixamo-layout names, GLB
coordinates). The template is Mesh2Motion's CC0 human model, whose hand has finger bones named like ours.

Steps: read the template's skinned hand; move each hand and finger bone onto the character's joints (turning bones to
follow the fingers, and the palm to match the thumb's side); scale it to the character's hand; then rebuild the body
minus its own hand plus the new hand as one closed surface on a fine grid, so there are no seams or holes.
"""
import os
import argparse
import json
import struct
from pathlib import Path

import numpy as np
import trimesh
from scipy import ndimage
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation
from skimage import measure

TEMPLATE = Path(os.environ.get("TURNAROUND_M2M_TEMPLATE", Path.home() / "src/mesh2motion-app/static/assets/human/model.glb"))
FINGERS = ("thumb", "index", "middle", "ring", "pinky")
SIDES = {"Left": "l", "Right": "r"}
BLEND_UP = 0.6   # the arm-to-hand blend starts this many hand-lengths up the forearm


# ---------- reading the template ----------
def read_glb(path):
    data = Path(path).read_bytes()
    n = struct.unpack("<I", data[12:16])[0]
    gltf = json.loads(data[20:20 + n])
    binary = data[20 + n + 8:]
    return gltf, binary


def accessor(gltf, binary, index):
    a = gltf["accessors"][index]
    view = gltf["bufferViews"][a["bufferView"]]
    dtype = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}[a["componentType"]]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}[a["type"]]
    start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
    stride = view.get("byteStride", 0) or np.dtype(dtype).itemsize * width
    rows = np.ndarray((a["count"], width), dtype=dtype, buffer=binary, offset=start, strides=(stride, np.dtype(dtype).itemsize))
    out = rows.astype(np.float64)
    if a.get("normalized"):
        out /= np.iinfo(dtype).max
    return out


def node_matrix(node):
    if "matrix" in node:
        return np.array(node["matrix"], float).reshape(4, 4).T
    m = np.eye(4)
    m[:3, :3] = Rotation.from_quat(node.get("rotation", [0, 0, 0, 1])).as_matrix() * np.array(node.get("scale", [1, 1, 1]))
    m[:3, 3] = node.get("translation", [0, 0, 0])
    return m


def load_template(path):
    gltf, binary = read_glb(path)
    nodes = gltf["nodes"]
    parent = {c: i for i, n in enumerate(nodes) for c in n.get("children", [])}
    world = {}

    def world_of(i):
        if i not in world:
            world[i] = (world_of(parent[i]) if i in parent else np.eye(4)) @ node_matrix(nodes[i])
        return world[i]

    mesh_node = next(i for i, n in enumerate(nodes) if "mesh" in n and "skin" in n)
    prim = gltf["meshes"][nodes[mesh_node]["mesh"]]["primitives"][0]
    verts = accessor(gltf, binary, prim["attributes"]["POSITION"])
    faces = accessor(gltf, binary, prim["indices"]).astype(np.int64).reshape(-1, 3)
    joints = accessor(gltf, binary, prim["attributes"]["JOINTS_0"]).astype(int)
    weights = accessor(gltf, binary, prim["attributes"]["WEIGHTS_0"])
    skin = gltf["skins"][nodes[mesh_node]["skin"]]
    joint_nodes = skin["joints"]
    names = [nodes[j].get("name", "") for j in joint_nodes]
    rest = [world_of(j) for j in joint_nodes]
    verts = trimesh.transform_points(verts, world_of(mesh_node))  # bind pose in world space
    parent_joint = {k: (joint_nodes.index(parent[j]) if parent.get(j) in joint_nodes else None) for k, j in enumerate(joint_nodes)}
    return dict(verts=verts, faces=faces, joints=joints, weights=weights, names=names, rest=rest, parent=parent_joint)


# ---------- posing ----------
def targets_for(side, J):
    """Template bone name -> world position on the character, for one hand."""
    s, S = SIDES[side], side
    t = {f"hand_{s}": J[f"{S}Hand"]["head"]}
    for f in FINGERS:
        name = f"{S}Hand{f.capitalize()}"
        for k in (1, 2, 3):
            t[f"{f}_0{k}_{s}"] = J[f"{name}{k}"]["head"]
        t[f"{f}_04_leaf_{s}"] = J[f"{name}3"]["tail"]
    return {k: np.array(v, float) for k, v in t.items()}


def frame(forward, across):
    """Rotation whose x axis is forward and whose y axis is as close to across as possible."""
    x = forward / np.linalg.norm(forward)
    z = np.cross(x, across); z /= np.linalg.norm(z)
    y = np.cross(z, x)
    return np.stack([x, y, z], axis=1)


def pose_hand(tpl, side, J):
    """New world matrices for the hand and finger bones (and identity-relative ones for the rest), plus the scale used."""
    s = SIDES[side]
    names, rest = tpl["names"], tpl["rest"]
    index = {n: i for i, n in enumerate(names)}
    T = targets_for(side, J)
    pos = lambda i: rest[i][:3, 3]
    hand = index[f"hand_{s}"]
    # Scale: the character's wrist-to-middle-knuckle distance over the template's.
    scale = np.linalg.norm(T[f"middle_01_{s}"] - T[f"hand_{s}"]) / np.linalg.norm(pos(index[f"middle_01_{s}"]) - pos(hand))
    new = {}
    # Hand bone: match the direction to the middle knuckle, and the index-to-pinky direction across the palm.
    r_fwd = pos(index[f"middle_01_{s}"]) - pos(hand)
    r_across = pos(index[f"index_01_{s}"]) - pos(index[f"pinky_01_{s}"])
    t_fwd = T[f"middle_01_{s}"] - T[f"hand_{s}"]
    t_across = T[f"index_01_{s}"] - T[f"pinky_01_{s}"]
    turn = frame(t_fwd, t_across) @ frame(r_fwd, r_across).T
    M = np.eye(4); M[:3, :3] = turn @ rest[hand][:3, :3]; M[:3, 3] = T[f"hand_{s}"]
    new[hand] = M
    # Fingers, parents first: each bone keeps its parent's turn, then turns the least to point at its next joint.
    for f in FINGERS:
        chain = [f"{f}_01_{s}", f"{f}_02_{s}", f"{f}_03_{s}", f"{f}_04_leaf_{s}"]
        for a, b in zip(chain[:-1], chain[1:]):
            i, j = index[a], index[b]
            p = tpl["parent"][i]
            inherited = new[p][:3, :3] @ rest[p][:3, :3].T
            d_rest = inherited @ (pos(j) - pos(i))
            d_new = T[b] - T[a]
            delta = rotation_between(d_rest, d_new)
            M = np.eye(4); M[:3, :3] = delta @ inherited @ rest[i][:3, :3]; M[:3, 3] = T[a]
            new[i] = M
        leaf = index[chain[-1]]
        M = np.eye(4); M[:3, :3] = new[index[chain[-2]]][:3, :3] @ rest[index[chain[-2]]][:3, :3].T @ rest[leaf][:3, :3]; M[:3, 3] = T[chain[-1]]
        new[leaf] = M
    return new, scale


def rotation_between(a, b):
    a = a / np.linalg.norm(a); b = b / np.linalg.norm(b)
    v = np.cross(a, b); c = float(a @ b)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else Rotation.from_rotvec(np.pi * _perp(a)).as_matrix()
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k * (1 / (1 + c))


def _perp(a):
    p = np.cross(a, [1, 0, 0]) if abs(a[0]) < 0.9 else np.cross(a, [0, 1, 0])
    return p / np.linalg.norm(p)


def posed_hand_mesh(tpl, side, J, body):
    """The template's hand in its relaxed rest pose, turned and stretched to fill the space of the character's own hand.

    Per-finger joints are not used: on a mitten-like hand they are guesses. The hand's direction comes from the wrist to
    the far end of the character's hand, its palm side from the predicted index and pinky knuckles, and its size along
    each axis from the character's hand itself, so the result has the proportions that were drawn."""
    s = SIDES[side]
    names = tpl["names"]; index = {n: i for i, n in enumerate(names)}
    hand_bones = {i for i, n in enumerate(names) if n.endswith(f"_{s}") and (n.startswith("hand_") or n.split("_")[0] in FINGERS)}
    w, jt = tpl["weights"], tpl["joints"]
    keep_v = np.where(np.isin(jt, list(hand_bones)), w, 0).sum(axis=1) > 0.5
    faces = tpl["faces"][keep_v[tpl["faces"]].all(axis=1)]
    pos = lambda n: tpl["rest"][index[n]][:3, 3]

    wrist = np.array(J[f"{side}Hand"]["head"]); knuckle = np.array(J[f"{side}HandMiddle1"]["head"])
    across_t = np.array(J[f"{side}HandIndex1"]["head"]) - np.array(J[f"{side}HandPinky1"]["head"])
    axis0 = (knuckle - wrist) / np.linalg.norm(knuckle - wrist)
    # The character's hand: body points past the wrist, near the hand's axis.
    P = body.sample(400000)
    rel = P - wrist; t = rel @ axis0
    r = np.linalg.norm(rel - np.outer(t, axis0), axis=1)
    length0 = np.linalg.norm(knuckle - wrist)
    own = P[(t > 0) & (t < length0 * 4) & (r < length0 * 1.6)]
    # Its direction: wrist to the centre of its far third.
    tt = (own - wrist) @ axis0
    tip = own[tt > np.percentile(tt, 66)].mean(axis=0)
    fwd_t = tip - wrist
    F_t = frame(fwd_t, across_t)
    # The template's hand frame, from its rest skeleton.
    fwd_r = pos(f"middle_04_leaf_{s}") - pos(f"hand_{s}")
    across_r = pos(f"index_01_{s}") - pos(f"pinky_01_{s}")
    F_r = frame(fwd_r, across_r)
    tv = (tpl["verts"][keep_v] - pos(f"hand_{s}")) @ F_r          # template hand in its own frame (x along the hand)
    cv = (own - wrist) @ F_t                                        # character's hand in its frame
    lo_t, hi_t = np.percentile(tv, 1, axis=0), np.percentile(tv, 99, axis=0)
    lo_c, hi_c = np.percentile(cv, 1, axis=0), np.percentile(cv, 99, axis=0)
    lo_c[0] = 0.0                                                   # the hand starts at the wrist
    scale = (hi_c - lo_c) / np.maximum(hi_t - lo_t, 1e-6)
    mapped = (tv - lo_t) * scale + lo_c
    out = np.zeros_like(tpl["verts"]); out[keep_v] = mapped @ F_t.T + wrist
    mesh = trimesh.Trimesh(out, faces, process=False)
    mesh.remove_unreferenced_vertices()
    return mesh, scale


# ---------- merging ----------
def cap_openings(mesh):
    """Close each open rim (MANO's wrist, for example) with a fan of triangles to the rim's centre, so it can be filled exactly."""
    m = trimesh.Trimesh(mesh.vertices.copy(), mesh.faces.copy(), process=True)
    edges = m.edges_sorted
    uniq, count = np.unique(edges, axis=0, return_counts=True)
    open_edges = uniq[count == 1]
    if len(open_edges) == 0:
        return m
    # Directed open edges, as they run in their faces, so the caps wind the same way as the surface.
    directed = m.edges[np.isin(m.edges_sorted.view([("a", int), ("b", int)]).ravel(), open_edges.view([("a", int), ("b", int)]).ravel())]
    nxt = {a: b for a, b in directed}
    verts, faces = list(m.vertices), list(m.faces)
    seen = set()
    for start in list(nxt):
        if start in seen:
            continue
        loop, v = [], start
        while v not in seen and v in nxt:
            seen.add(v); loop.append(v); v = nxt[v]
        if len(loop) < 3:
            continue
        centre = len(verts); verts.append(m.vertices[loop].mean(axis=0))
        for a, b in zip(loop, loop[1:] + loop[:1]):
            faces.append([b, a, centre])        # reversed, because the rim edges run the other way round the cap
    capped = trimesh.Trimesh(np.array(verts), np.array(faces), process=True)
    if capped.volume < 0:
        capped.invert()
    return capped


def finger_offset(hand, thickness):
    """How far (in metres) to grow the fingers' surface so they are `thickness` times as thick: from the fingers' typical
    radius, measured on the placed MANO hand as each finger vertex's distance from its finger's bones."""
    if thickness == 1.0 or "mano" not in hand.metadata:
        return 0.0
    m = hand.metadata["mano"]
    J, tips, V, W = m["joints"], m["tips"], m["vertices"], m["weights"]
    # Finger chains in MANO's joint order (index, middle, pinky, ring, thumb), each ending at its fingertip.
    tip_of = {3: tips[1], 6: tips[2], 9: tips[4], 12: tips[3], 15: tips[0]}
    radii = []
    for j in range(1, 16):
        if j in (13, 14):          # the thumb's base sits in the palm
            continue
        a, b = J[j], (J[j + 1] if j not in tip_of else tip_of[j])
        own = W.argmax(axis=1) == j
        ab = b - a; u = np.clip(((V[own] - a) @ ab) / (ab @ ab), 0, 1)
        radii.append(np.linalg.norm(V[own] - a - u[:, None] * ab, axis=1))
    return float((thickness - 1.0) * np.median(np.concatenate(radii)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("body")
    parser.add_argument("joints")
    parser.add_argument("output")
    parser.add_argument("--template", default=str(TEMPLATE))
    parser.add_argument("--pitch", type=float, default=0.003)
    parser.add_argument("--faces", type=int, default=0, help="simplify to this many faces (0 keeps all)")
    parser.add_argument("--hands-only", help="also save the posed template hands here, for checking")
    parser.add_argument("--source", choices=("template", "mano"), default="template",
                        help="template: Mesh2Motion's CC0 hand (any use). mano: a fitted MANO hand (non-commercial research only)")
    parser.add_argument("--finger-thickness", type=float, default=1.0,
                        help="with --source mano: finger thickness against MANO's own (1.3 = 30%% thicker, up to about 2); the palm and wrist stay as they are")
    parser.add_argument("--fingers", type=int, choices=(4, 5), default=5, help="with --source mano: 4 drops the little finger (thumb and three, as cartoons often have)")
    parser.add_argument("--finger-spread", type=float, default=None,
                        help="degrees to fan the fingers apart (the little finger twice as far); default grows with thickness so thick fingers stay apart")
    parser.add_argument("--wrist-thickness", type=float, default=1.0, help="with --source mano: scale the new hand's wrist end, to match the forearm at the join (1.1 = 10%% thicker)")
    parser.add_argument("--hand-offset", type=float, default=0.0, help="with --source mano: move the new hand along the arm from the wrist (the arm's narrowest point), as a fraction of the hand's length: + toward the fingers, - up the arm")
    parser.add_argument("--hand-smooth", type=float, default=1.5, help="smoothing over the new hand, in grid cells: takes off MANO's fine wrinkles")
    parser.add_argument("--report", help="also write the report (the JSON printed at the end) to this file")
    parser.add_argument("--join-smooth", type=float, default=3.0, help="extra smoothing across the forearm-to-hand join, in grid cells")
    args = parser.parse_args()

    body = trimesh.load(args.body, force="mesh", process=False)
    J = json.load(open(args.joints))["joints"]
    hands, report = [], {}
    if args.source == "mano":
        import mano_fit
        for side in SIDES:
            spread = args.finger_spread if args.finger_spread is not None else \
                8.0 * max(args.finger_thickness - 1.0, 0.0) + (5.0 if args.fingers == 4 else 0.0)
            mesh, info = mano_fit.fit(side, J, body, spread=spread, fingers=args.fingers, wrist=args.wrist_thickness, offset=args.hand_offset)
            hands.append((side, mesh)); report[side] = info
        # Beside the output, for rig_joints.py: the hands' real finger joints and skin weights (see hand_rig.py).
        np.savez(Path(args.output).with_suffix(".hands.npz"), bones=np.array(mano_fit.BONES),
                 **{f"{side}_{k}": v for side, m in hands for k, v in m.metadata["mano"].items()})
    else:
        tpl = load_template(args.template)
        for side in SIDES:
            mesh, scale = posed_hand_mesh(tpl, side, J, body)
            hands.append((side, mesh))
            report[side] = dict(scale=[round(float(x), 3) for x in scale], faces=len(mesh.faces))
    if args.hands_only:
        trimesh.util.concatenate([m for _, m in hands]).export(args.hands_only)

    pitch = args.pitch
    # Room around everything, including how far thickened fingers grow past the hand model and the smoothing's reach.
    grow = max(finger_offset(m, args.finger_thickness) for _, m in hands) if args.source == "mano" else 0.0
    room = (4 + 3 * max(args.hand_smooth, args.join_smooth)) * pitch + grow
    lo = np.minimum(body.bounds[0], np.min([m.bounds[0] for _, m in hands], axis=0)) - room
    hi = np.maximum(body.bounds[1], np.max([m.bounds[1] for _, m in hands], axis=0)) + room
    shape = np.ceil((hi - lo) / pitch).astype(int) + 1
    vox = body.voxelized(pitch).fill()
    idx = np.round((vox.points - lo) / pitch).astype(int)
    inside = np.zeros(shape, bool)
    ok = (idx >= 0).all(1) & (idx < shape).all(1)
    inside[tuple(idx[ok].T)] = True
    inside = ndimage.binary_fill_holes(inside)
    # Signed distance (in cells) for the whole body, hand included. Beyond each wrist it gets replaced by the new hand's,
    # with a gradual blend across a band around the wrist, so the arm's cross-section morphs into the hand's: an exact join
    # with no ledge or overhang on either side.
    pad = 2
    inside = np.pad(inside, pad); lo_p = lo - pad * pitch; shape_p = np.array(inside.shape)
    sdf = (ndimage.distance_transform_edt(~inside) - ndimage.distance_transform_edt(inside)).astype(np.float32)
    del inside
    changed = np.zeros(sdf.shape, bool)       # cells the hands were allowed to change, for the check at the end
    for side, hand in hands:
        wrist = np.array(J[f"{side}Hand"]["head"]); knuckle = np.array(J[f"{side}HandMiddle1"]["head"])
        length = np.linalg.norm(knuckle - wrist)
        # Measure along the forearm, which is how the new hand is lined up: the blend then runs straight down the arm.
        axis = wrist - np.array(J[f"{side}ForeArm"]["head"]); axis /= np.linalg.norm(axis)
        fat = finger_offset(hand, args.finger_thickness) / pitch if args.source == "mano" else 0.0   # in cells
        # Where the new hand's own wrist is along the arm (the MANO hand may sit up the forearm from the wrist joint):
        # the sleeve and the blend start from there.
        t_start = float((hand.metadata["mano"]["joints"][0] - wrist) @ axis) if "mano" in hand.metadata else 0.0
        reach = float(((hand.vertices - wrist) @ axis).max())          # how far the new hand extends past the wrist
        up = BLEND_UP * reach                                            # the blend runs from this far up the forearm to the wrist
        radius = max(length * 2.0, reach)
        # Work in a box around the hand only.
        corners = np.array([wrist - radius - axis * (up * 1.2 - t_start), wrist + radius + reach * 1.3])
        corners = np.array([corners.min(0), corners.max(0)])
        margin = 3 + int(np.ceil(fat))
        box_lo = np.clip(np.floor((np.minimum(corners.min(0), hand.bounds[0]) - lo_p) / pitch).astype(int) - margin, 0, shape_p)
        box_hi = np.clip(np.ceil((np.maximum(corners.max(0), hand.bounds[1]) - lo_p) / pitch).astype(int) + margin, 0, shape_p)
        sl = tuple(slice(a, b) for a, b in zip(box_lo, box_hi))
        sub_shape = box_hi - box_lo
        closed = cap_openings(hand)
        h = np.zeros(sub_shape, bool)
        if closed.is_watertight:
            hv = closed.voxelized(pitch).fill()
            hidx = np.round((hv.points - lo_p) / pitch).astype(int) - box_lo
            ok_h = (hidx >= 0).all(1) & (hidx < sub_shape).all(1)
            h[tuple(hidx[ok_h].T)] = True
        else:
            pts = np.vstack([hand.sample(int(hand.area / pitch ** 2 * 20)), hand.vertices])
            hidx = np.clip(np.round((pts - lo_p) / pitch).astype(int) - box_lo, 0, sub_shape - 1)
            h[tuple(hidx.T)] = True
            h = ndimage.binary_fill_holes(ndimage.binary_closing(h, iterations=1))
        report.setdefault("hand_fill", {})[side] = "exact" if closed.is_watertight else "sampled"
        X = np.stack(np.meshgrid(*[lo_p[i] + pitch * np.arange(box_lo[i], box_hi[i]) for i in range(3)], indexing="ij"), axis=-1)
        pinky = None
        if "mano" in hand.metadata and int(hand.metadata["mano"]["fingers"]) == 4:
            # Four fingers: carve away the little finger, i.e. every cell nearest to MANO surface that mostly follows the
            # little finger's bones (MANO joints 7-9); the smoothing below rounds off the palm's edge where it was.
            mano = hand.metadata["mano"]
            pinky = mano["weights"][:, 7:10].sum(axis=1)
            _, nv = cKDTree(mano["vertices"]).query(X[h], k=4)
            hv = np.argwhere(h)[pinky[nv].mean(axis=1) > 0.5]
            h[tuple(hv.T)] = False
            report.setdefault("pinky_cells_removed", {})[side] = int(len(hv))
            # The palm was built for five fingers, so without the little finger it sticks out past the ring finger like a
            # stump. Trim it along a straight edge from the wrist's outer edge to the ring finger's outer edge at its
            # knuckle (allowing for the thickened finger), so the hand's outline carries on from the forearm's.
            Jm = mano["joints"]
            out = Jm[7] - Jm[1]; out -= (out @ axis) * axis; out /= np.linalg.norm(out)     # across the palm, toward where the little finger was
            ring_v = mano["vertices"][mano["weights"].argmax(axis=1) == 10]
            seg = Jm[11] - Jm[10]; u = np.clip(((ring_v - Jm[10]) @ seg) / (seg @ seg), 0, 1)
            ring_r = float(np.median(np.linalg.norm(ring_v - Jm[10] - u[:, None] * seg, axis=1))) + fat * pitch
            cell = np.argwhere(h); P = X[h]
            tc, cc = (P - wrist) @ axis, (P - wrist) @ out
            slab = (tc > t_start) & (tc < t_start + 3 * pitch)
            a_t, a_c = t_start, float(cc[slab].max()) if slab.any() else float(cc.max())
            b_t, b_c = float((Jm[10] - wrist) @ axis), float((Jm[10] - wrist) @ out) + ring_r
            line = a_c + (b_c - a_c) * np.clip((tc - a_t) / max(b_t - a_t, 1e-6), 0, 1)
            cut = (tc > t_start) & (tc < b_t + ring_r) & (cc > line)
            h[tuple(cell[cut].T)] = False
            report.setdefault("palm_trimmed_cells", {})[side] = int(cut.sum())
        sdf_h = (ndimage.distance_transform_edt(~h) - ndimage.distance_transform_edt(h)).astype(np.float32)
        if fat > 0:
            # Thicker fingers: grow the hand's surface outward by `fat` cells, by how much each spot belongs to a finger
            # (MANO's own skin weights: everything not on the palm's joint), so the palm and wrist keep their shape.
            mano = hand.metadata["mano"]
            zone = sdf_h < fat + 2
            _, near_v = cKDTree(mano["vertices"]).query(X[zone], k=8)
            finger = 1.0 - mano["weights"][:, 0] - (pinky if pinky is not None else 0.0)    # a removed little finger does not grow back
            sdf_h[zone] -= fat * np.clip(finger[near_v].mean(axis=1), 0, 1)
            report.setdefault("finger_offset_mm", {})[side] = round(float(fat * pitch * 1000), 1)
        rel = X - wrist; t = rel @ axis
        r = np.linalg.norm(rel - t[..., None] * axis, axis=-1)
        near = r < radius
        # Which cells belong to this arm: cut the body's solid across the forearm, take the piece joined to the wrist (and
        # the new hand), and give every cell to whichever solid is nearest, this arm's or anything else's. Unlike a
        # nearest-bone rule this cannot claim the sides of a wide belly or hip, which lie closer to the arm bones than to
        # the spine but are not part of the arm.
        solid = sdf[sl] < 0
        lab, _ = ndimage.label(solid & (t > t_start - up * 1.3))
        ball = (np.linalg.norm(rel, axis=-1) < length * 0.6) & (lab > 0)
        arm = h.copy()
        if ball.any():
            arm |= lab == np.bincount(lab[ball]).argmax()
        # If the arm's piece runs outside the work area, the hand or forearm is touching the body (hands on hips).
        report.setdefault("arm_touches_body", {})[side] = bool((arm & ~near).any())
        nearest = ndimage.distance_transform_edt(~(solid | arm), return_distances=False, return_indices=True)
        own = arm[tuple(nearest)] & near
        del lab, ball, nearest, solid, arm
        # Extend the new hand's wrist up the forearm as a straight sleeve of its own cross-section, so there is a shape to
        # blend toward all along the band: each cell before the hand's wrist ring takes the hand's distance at that ring.
        t0 = t_start + 0.06 * reach
        behind = (t < t0) & near
        if behind.any():
            P = X[behind] + (t0 - t[behind])[:, None] * axis
            coords = ((P - lo_p) / pitch - box_lo).T
            sdf_h[behind] = ndimage.map_coordinates(sdf_h, coords, order=1, mode="nearest")
        w = np.clip((t - t_start + up) / up, 0.0, 1.0)                             # 0 up the forearm, 1 at the wrist and beyond
        w = w * w * (3 - 2 * w)                                          # smooth start and end of the blend
        w[~own] = 0.0
        block = sdf[sl]
        # Cells owned by this arm blend to the new hand; everywhere else the body stays as it was, with the new hand
        # merged in (the sleeve part behind the wrist excluded) in case a finger reaches past the ownership boundary.
        other = ~own & (t > 0)
        block[other] = np.minimum(block[other], sdf_h[other])
        block[own] = (1 - w[own]) * block[own] + w[own] * sdf_h[own]
        # Smooth the new hand lightly (MANO's fine wrinkles read as an old person's hand on a cartoon body) and the join
        # more (MANO's wrist edge is uneven, and the shapes meet there), only on this arm's cells.
        def ramp(x):
            x = np.clip(x, 0.0, 1.0); return x * x * (3 - 2 * x)
        if args.hand_smooth > 0:
            a = ramp((t - t_start) / (0.05 * reach)) * own
            block += a * (ndimage.gaussian_filter(block, args.hand_smooth) - block)
        if args.join_smooth > 0:
            a = ramp((t - (t_start - up)) / (0.7 * up)) * ramp(((t_start + 0.2 * reach) - t) / (0.15 * reach)) * own
            block += a * (ndimage.gaussian_filter(block, args.join_smooth) - block)
        changed[sl] |= own & (t > t_start - up * 1.05)
        del X, rel, t, r, sdf_h, h, own
    sdf = ndimage.gaussian_filter(sdf, 0.8)
    lo = lo_p
    verts, faces, _, _ = measure.marching_cubes(sdf, 0.0)
    mesh = trimesh.Trimesh(verts * pitch + lo, faces, process=True)
    if mesh.volume < 0:          # marching cubes' winding here faces inward; textures need outward faces
        mesh.invert()
    # Keep the main piece before smoothing: smoothing a loose fragment of a few faces can fling it into long spikes.
    pieces = mesh.split(only_watertight=False)
    mesh = max(pieces, key=lambda m: len(m.faces))
    report["dropped"] = sorted((dict(faces=len(p.faces), at=[round(float(x), 3) for x in p.bounds.mean(0)]) for p in pieces if p is not mesh),
                               key=lambda d: -d["faces"])[:5]
    trimesh.smoothing.filter_taubin(mesh, iterations=5)
    # Away from the hands, put the surface back exactly on the original: the grid rebuild leaves faint terraces on broad
    # gentle curves (rings on a belly). Each vertex moves onto the tangent plane of the nearest point of the original
    # surface, fully from a few cells outside the hands' work areas, fading to nothing at their edge.
    away = ndimage.distance_transform_edt(~changed)
    c = np.clip(np.round((mesh.vertices - lo) / pitch).astype(int), 0, np.array(changed.shape) - 1)
    k = np.clip((away[tuple(c.T)] - 2) / 6, 0, 1)[:, None]
    del away
    ref, ref_face = trimesh.sample.sample_surface_even(body, 3000000)
    ref_n = body.face_normals[ref_face]
    _, nearest_ref = cKDTree(ref).query(mesh.vertices)
    off = np.einsum("ij,ij->i", mesh.vertices - ref[nearest_ref], ref_n[nearest_ref])[:, None]
    # Only where the nearest original point is clearly this same bit of surface (close, facing the same way); in thin
    # spots and creases the nearest point can be on the opposite side.
    same = (np.abs(off[:, 0]) < 2 * pitch) & (np.einsum("ij,ij->i", mesh.vertex_normals, ref_n[nearest_ref]) > 0.7)
    k = k * same[:, None]
    mesh.vertices = mesh.vertices - k * off * ref_n[nearest_ref]
    report["snapped"] = round(float((k > 0.99).mean()), 3)
    del ref, ref_n
    if args.faces and len(mesh.faces) > args.faces:
        small = mesh.simplify_quadric_decimation(face_count=args.faces)
        if small.is_watertight:
            mesh = small
    # Everything outside the hands' work areas must come through unchanged (up to the remesh's own small rounding), in
    # both directions: no original surface lost, and no new surface where there was none.
    def outside_change(P):
        c = np.clip(np.round((P - lo) / pitch).astype(int), 0, np.array(changed.shape) - 1)
        return P[~changed[tuple(c.T)]]
    old_pts, new_pts = outside_change(body.sample(40000)), outside_change(mesh.sample(40000))
    lost = cKDTree(mesh.sample(1500000)).query(old_pts)[0]
    added = cKDTree(body.sample(1500000)).query(new_pts)[0]
    report["body_moved"] = dict(lost_max=round(float(lost.max()), 4), added_max=round(float(added.max()), 4),
                                p99=round(float(np.percentile(np.r_[lost, added], 99)), 4))
    report["merged"] = dict(longest_edge_cells=round(float(mesh.edges_unique_length.max() / pitch), 1), watertight=bool(mesh.is_watertight), pieces=int(mesh.body_count), dropped_faces=int(sum(len(p.faces) for p in pieces) - len(mesh.faces)), faces=len(mesh.faces), euler=int(mesh.euler_number),
                            outward=bool(mesh.volume > 0), volume_vs_body=round(float(mesh.volume / body.volume), 3))
    mesh.export(args.output)
    print(json.dumps(report))
    if args.report:
        open(args.report, "w").write(json.dumps(report))


if __name__ == "__main__":
    main()
