#!/usr/bin/env python
"""Skin weights that follow the body's interior, like Mixamo's, for an existing rig's skeleton.

  geo_weights.py MODEL.glb SHAPE.glb JOINTS.json OUT.weights.bin [--pitch 0.012] [--tau 0.035]

MODEL.glb is the model the rig skins (its vertices in file order, as rig_joints.py reads them); SHAPE.glb is the same
character as one closed surface (a run's shape.glb from solidify.py) in the same frame; JOINTS.json gives the bones
(rig_joints.py's joints.json, kept as it is). Writes OUT.weights.bin in rig_joints.py's format: per vertex 4 bone indices
then 4 weights out of 255.

How: fill SHAPE's inside on a voxel grid, measure for every bone the shortest path *through the body* from its segment
(Dijkstra on the voxel graph), weight each voxel by exp(-(d_bone - d_nearest) / tau), keep the 4 strongest, and give each
vertex its nearest inside voxel's weights. A tail joined only at the pelvis is then far from the legs (the path has to go
round through the pelvis) and follows the hips, however close its tip lies to a foot. The leg bones' sources start a
little below the hip socket, so the pelvis region (and anything rooted there) belongs to Hips/Spine, not to one thigh.
Run with ~/src/mia-env/bin/python (trimesh, scipy).
"""
import argparse, json, time
from pathlib import Path

import numpy as np
import trimesh
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.spatial import cKDTree

INFLUENCES = 4
LEG_SKIP = 0.25
SMOOTH_PASSES = 1
DENSE_PASSES = 12   # ~8 % of the height on a 400k-face surface: joints bend over a band, not a crease
COARSE_PASSES = 20   # blend width on the ~30,000-vertex heat surface
MODEL_PASSES = 4     # final smoothing over the model's own (welded) surface
SURFACE_PASSES = 6   # smoothing along the closed surface: a few triangle rings


def compute(V, shape, names, joints, pitch=0.010, tau=0.018, log=print, reach=None, rigid_hands=True, heat=None, faces=None, guide=None):
    """Per-vertex (bones, weights) arrays, 4 influences, weights summing to 255 (see the module docstring)."""
    t0 = time.time()
    if reach is None:   # ~11 % of the height: a thick thigh or a head stays within it of its own bone, a tail doesn't
        reach = 0.11 * float(shape.bounds[1][1] - shape.bounds[0][1])
    if shape is None or not shape.is_watertight:
        log("no closed shape: filling the model itself (gaps narrower than two cells are closed)")
    lo = np.minimum(shape.bounds[0], V.min(0)) - 3 * pitch
    hi = np.maximum(shape.bounds[1], V.max(0)) + 3 * pitch
    dims = np.ceil((hi - lo) / pitch).astype(int) + 1
    surface = np.zeros(dims, bool)
    pts, _ = trimesh.sample.sample_surface_even(shape, int(shape.area / pitch ** 2 * 4))
    idx = np.clip(np.round((np.r_[pts, shape.vertices] - lo) / pitch).astype(int), 0, dims - 1)
    surface[tuple(idx.T)] = True
    if shape.is_watertight:
        inside = ndimage.binary_fill_holes(surface)   # closed: no gap-closing, which glues a tail to a leg it passes close to
    else:
        inside = ndimage.binary_fill_holes(ndimage.binary_closing(surface, iterations=2)) | surface
    cells = np.argwhere(inside)
    n = len(cells)
    index = -np.ones(dims, np.int64)
    index[tuple(cells.T)] = np.arange(n)
    rows, cols, lens = [], [], []
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for dz in (-1, 0, 1):
                if (dx, dy, dz) <= (0, 0, 0):
                    continue
                q = cells + (dx, dy, dz)
                ok = np.all((q >= 0) & (q < dims), axis=1)
                j = np.full(n, -1); j[ok] = index[tuple(q[ok].T)]
                keep = j >= 0
                rows.append(np.nonzero(keep)[0]); cols.append(j[keep])
                lens.append(np.full(keep.sum(), pitch * np.sqrt(dx * dx + dy * dy + dz * dz)))
    r, c, w = np.concatenate(rows), np.concatenate(cols), np.concatenate(lens)
    graph = coo_matrix((np.r_[w, w], (np.r_[r, c], np.r_[c, r])), shape=(n, n)).tocsr()
    centres = lo + cells * pitch
    tree = cKDTree(centres)
    D = np.empty((len(names), n), np.float32)
    for b, name in enumerate(names):
        head, tail = np.array(joints[name]["head"]), np.array(joints[name]["tail"])
        start = LEG_SKIP if name.endswith("UpLeg") else 0.0
        seg = head[None] + np.linspace(start, 1, 24)[:, None] * (tail - head)[None]
        _, src = tree.query(seg)
        D[b] = dijkstra(graph, indices=np.unique(src), min_only=True)
    D[~np.isfinite(D)] = 1e3
    nearest_d = D.min(0)
    W = np.exp(-(D - nearest_d[None]) / tau)
    # Parts no human bone reaches (a tail, a fin): further than `reach` from every bone through the body. They follow the
    # hips rigidly, blended in over the last part of the reach, so the leg nearest their root can't drag them.
    W = W / W.sum(0, keepdims=True)
    hips = names.index("Hips")
    if rigid_hands:   # the guessed fingers rarely match a character's (three thick fingers, a mitten): hands move as one
        for side in ("Left", "Right"):
            hand = names.index(f"{side}Hand")
            for b, name in enumerate(names):
                if name.startswith(f"{side}Hand") and name != f"{side}Hand":
                    W[hand] += W[b]; W[b] = 0
    if reach:
        # Parts no bone reaches (further than `reach` through the body) move rigidly with the bone they grow from — big
        # ears with the head, long finger tips with the hand — and a part growing from a thigh (a tail) with the hips, so a
        # stride can't drag it. Blended in over the last 40 % of the reach.
        root = np.argmin(D, axis=0)
        owner = np.array([hips if names[b].endswith("UpLeg") else   # a tail grows from the pelvis/thigh; feet keep their own bones
                          names.index(names[b][:names[b].index("Hand") + 4]) if "Hand" in names[b] else b
                          for b in range(len(names))])[root]
        follow = np.clip((nearest_d - 0.6 * reach) / (0.4 * reach), 0, 1)
        follow = follow * follow * (3 - 2 * follow)                     # smoothstep
        W *= (1 - follow)[None]
        W[owner, np.arange(n)] += follow
        far = follow > 0.5
        log(f"far parts: {int(far.sum())} of {n} inside cells, {int((far & (owner == hips)).sum())} of them follow the hips (reach {reach:.3f})")
    if heat is not None:
        return _from_heat(V, heat, names, tree, follow if reach else None, owner if reach else None, rigid_hands, log, t0, shape, faces,
                          head=joints.get("Head"), height=float(shape.bounds[1][1] - shape.bounds[0][1]), joints=joints, guide=guide)
    # smooth across neighbouring cells (a few averaging passes over the 26-neighbour graph), so the blend between two
    # bones is gradual rather than a step from one cell to the next
    degree = np.asarray(graph.getnnz(axis=1)).astype(np.float32)
    adjacency = graph.copy(); adjacency.data[:] = 1.0
    for _ in range(SMOOTH_PASSES):
        W = (W + (adjacency @ W.T).T) / (1.0 + degree)[None]
    # Carry the field onto the closed surface, smooth it ALONG that surface, then give each model vertex the mix of its
    # nearest surface points. Reading the grid directly let neighbouring vertices of the model's many small pieces land
    # in cells with different weights, and those pieces tore apart in clips.
    S = np.asarray(shape.vertices)
    dist, near = tree.query(S, k=4)
    mix = 1.0 / np.maximum(dist, pitch * 0.25); mix /= mix.sum(1, keepdims=True)
    Ws = np.einsum("vk,bvk->vb", mix.astype(np.float32), W[:, near])            # (surface vertices, bones)
    edges = shape.edges_unique
    m = len(S)
    adj = coo_matrix((np.ones(2 * len(edges), np.float32), (np.r_[edges[:, 0], edges[:, 1]], np.r_[edges[:, 1], edges[:, 0]])), shape=(m, m)).tocsr()
    deg = np.asarray(adj.sum(1)).ravel() + 1.0
    for _ in range(SURFACE_PASSES):
        Ws = (Ws + adj @ Ws) / deg[:, None]
    stree = cKDTree(S)
    dist, near = stree.query(V, k=6)
    mix = 1.0 / np.maximum(dist, 1e-4); mix /= mix.sum(1, keepdims=True)
    Wv = np.einsum("vk,vkb->vb", mix.astype(np.float32), Ws[near])
    Wv = smooth_on_model(V, faces, Wv)
    if joints is not None and faces is not None and RULES["arm_reach"]:
        Wv = arm_reach(V, faces, Wv, names, joints, float(shape.bounds[1][1] - shape.bounds[0][1]), log)
    if joints is not None:
        if RULES["limb_gate"]:
            Wv = limb_gate(V, Wv, names, joints, log)   # last, so no smoothing blurs an arm back onto a leg
    if RULES["forearm_split"]:
        Wv = forearm_split(Wv, names, log)
    Wv = finite_weights(V, Wv, log)
    bones, weights = top_four(Wv)
    q = np.rint(weights * 255).astype(np.int32)
    q[:, 0] += 255 - q.sum(1)
    log(f"weights: {n} inside cells, {len(names)} bones, {time.time() - t0:.1f}s")
    return bones.astype(np.uint8), np.clip(q, 0, 255).astype(np.uint8)


def _from_heat(V, heat, names, tree, follow, owner, rigid_hands, log, t0, dense, faces=None, head=None, height=1.0, joints=None, guide=None):
    """Blender's bone-heat weights (bone_heat.py) on the decimated closed surface, with the same two rules as the
    geodesic path: parts no bone reaches move with the bone they grow from (a tail with the hips), hands rigid. Then
    smoothed a little along that surface and given to the model's vertices by their nearest surface points."""
    S, F, H = heat["vertices"].astype(np.float64), heat["faces"], heat["weights"].astype(np.float32)
    hips = names.index("Hips")
    empty = H.sum(1) == 0
    H[empty, hips] = 1.0
    if follow is not None:
        _, cell = tree.query(S)
        f, o = follow[cell].astype(np.float32), owner[cell]
        H *= (1 - f)[:, None]
        H[np.arange(len(S)), o] += f
    if rigid_hands:
        for side in ("Left", "Right"):
            hand = names.index(f"{side}Hand")
            for b, name in enumerate(names):
                if name.startswith(f"{side}Hand") and name != f"{side}Hand":
                    H[:, hand] += H[:, b]; H[:, b] = 0
    if head is not None:
        rigid_head(S, H, names, head, height)
    if joints:
        torso_flanks(S, H, names, joints, height)
        if RULES["reach_gate"]:
            reach_gate(S, F, H, names, joints, height, log)
    # widen the blends along the coarse surface (edges ~1 % of the height): a joint should bend over about the limb's
    # width, not a crease a few triangles wide
    ce = np.unique(np.sort(np.r_[F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]], axis=1), axis=0)
    cadj = coo_matrix((np.ones(2 * len(ce), np.float32), (np.r_[ce[:, 0], ce[:, 1]], np.r_[ce[:, 1], ce[:, 0]])), shape=(len(S), len(S))).tocsr()
    cdeg = np.asarray(cadj.sum(1)).ravel() + 1.0
    for _ in range(COARSE_PASSES):
        H = (H + cadj @ H) / cdeg[:, None]
    # onto the dense closed surface (a few nearby coarse points each), smoothed along it, then each model vertex takes
    # its single nearest dense point: blending several coarse points per model vertex mixed in points from the other
    # side of narrow gaps (inner thighs, an arm against the body) and speckled the skin in clips
    D_ = np.asarray(dense.vertices)
    dist, near = cKDTree(S).query(D_, k=3)
    mix = 1.0 / np.maximum(dist, 1e-5); mix /= mix.sum(1, keepdims=True)
    Hd = np.einsum("vk,vkb->vb", mix.astype(np.float32), H[near])
    edges = dense.edges_unique
    m = len(D_)
    adj = coo_matrix((np.ones(len(edges) * 2, np.float32), (np.r_[edges[:, 0], edges[:, 1]], np.r_[edges[:, 1], edges[:, 0]])), shape=(m, m)).tocsr()
    deg = np.asarray(adj.sum(1)).ravel() + 1.0
    for _ in range(DENSE_PASSES):
        Hd = (Hd + adj @ Hd) / deg[:, None]
    # each model vertex: a distance-weighted mix of its 12 nearest dense points, so the weights are one continuous field
    # in space and the model's overlapping layers (native Pixal3D: ~27,000 pieces) move together instead of through each other
    dist, near = cKDTree(D_).query(V, k=12)
    # exp(-(d/s)^2) relative to each vertex's nearest point (dist is sorted): the same weights once normalised, but a
    # part far from the closed surface (hair, a loose back piece) no longer underflows to 0/0 = NaN weights
    z = (dist / max(float(np.median(dist[:, -1])), 1e-6)) ** 2
    mix = np.exp(-(z - z[:, :1])).astype(np.float32); mix /= mix.sum(1, keepdims=True)
    Wv = np.einsum("vk,vkb->vb", mix, Hd[near])
    if guide is not None:
        Wv = arm_cap(Wv, names, guide, log)
        if RULES["leg_cap"]:
            Wv = leg_cap(Wv, names, guide, log)
        if RULES["hand_cap"]:
            Wv = hand_cap(Wv, names, guide, log)
    Wv = smooth_on_model(V, faces, Wv)
    if joints is not None and faces is not None and RULES["arm_reach"]:
        Wv = arm_reach(V, faces, Wv, names, joints, height, log)
    if head is not None and RULES["head_final"]:
        # again on the model's own vertices: the smoothing passes above (8 % of the height on the dense surface) carry
        # the neck's weight back up over the jaw, and the lower face bent with the neck in every clip (em680 elf)
        Wv = np.asarray(Wv, np.float32).copy()
        rigid_head(V, Wv, names, head, height)
    if joints is not None:
        if RULES["limb_gate"]:
            Wv = limb_gate(V, Wv, names, joints, log)   # last, so no smoothing blurs an arm back onto a leg
    if RULES["forearm_split"]:
        Wv = forearm_split(Wv, names, log)
    Wv = finite_weights(V, Wv, log)
    bones, weights = top_four(Wv)
    q = np.rint(weights * 255).astype(np.int32)
    q[:, 0] += 255 - q.sum(1)
    log(f"weights: bone heat on {len(S)} surface vertices, carried over {m} dense ones (+ far-part and hand rules), {time.time() - t0:.1f}s")
    return bones.astype(np.uint8), np.clip(q, 0, 255).astype(np.uint8)



def finite_weights(V, Wv, log):
    """Never ship NaN: a NaN weight becomes a garbage byte in the GLB and its vertex flies off in every clip. A vertex
    without valid weights takes its nearest valid vertex's (the model_qa rig check 'weights valid' guards the file)."""
    bad = ~np.isfinite(Wv).all(1)
    if bad.any():
        good = np.where(~bad)[0]
        Wv = Wv.copy()
        Wv[bad] = Wv[good[cKDTree(V[good]).query(V[bad])[1]]]
        log(f"weights: {int(bad.sum())} vertices had no valid weights; they follow their nearest neighbour")
    return Wv

def rigid_head(S, H, names, head, height):
    """The head moves as one piece, as in a Mixamo rig: above the chin (the Head bone's root) the weight bone heat gives
    the neck, the spine and the collarbones goes to the head, ramped in over a band around the chin. A big head over
    narrow shoulders (a Mewtwo's jaw hangs beside the collarbones) otherwise took up to a third of its lower face from the
    collarbones, so raising the arms dragged the face; the upper arms (always below the chin in an A- or T-pose) reached
    the back of the skull the same way. The forearms' and hands' weight is left alone (a hand raised to the face)."""
    chin = float(head["head"][1])
    ramp = np.clip((S[:, 1] - (chin - 0.01 * height)) / (0.04 * height), 0, 1).astype(np.float32)
    h = names.index("Head")
    for b, name in enumerate(names):
        if name in ("Neck", "LeftShoulder", "RightShoulder", "LeftArm", "RightArm") or name.startswith("Spine"):
            moved = H[:, b] * ramp
            H[:, h] += moved
            H[:, b] -= moved


FLANK_BAND = 0.03       # of the height: below the armpit the upper arm's pull fades out over this (0.10 and 0.18 measured no better)
FLANK_TO_COLLAR = 0.0   # share of the flank the collarbone takes instead of the chest (0.4 measured no better)
BLADE_BAND = 0.03       # of the height: inside the shoulder joint the upper arm's weight fades out over this
BLADE_TO_COLLAR = 0.5   # share of it the collarbone takes; the rest goes to the chest


def torso_flanks(S, H, names, joints, height):
    """The sides of the chest and the lower shoulder blades move with the chest, as in a Mixamo rig. In an A-pose the
    arm hangs close to the body, and bone heat leaks across that gap: the flank from the armpit down to the waist took
    weight from the upper arm, so raising the arms pulled a triangular wing of torso up after them (seen from behind,
    the lower shoulder blades). Seen from the front, the arm's own skin lies within one arm-radius of the bone; whatever
    lies further than that on the body's side of it (below it in a T-pose, below and inward in an A-pose) is torso, and
    the upper arm's weight there goes to the chest bone, ramped in over a band so the armpit still blends. The radius is
    measured on the model's own upper arm (near the elbow, where it is clear of the body), so a slim or a bulky
    character gets its own."""
    chest = next((n for n in ("Spine2", "Spine1", "Spine") if n in names and n in joints), None)
    if chest is None:
        return
    c = names.index(chest)
    centre = float(joints[chest]["head"][0])
    for side in ("Left", "Right"):
        arm = f"{side}Arm"
        if arm not in names or arm not in joints:
            continue
        a = names.index(arm)
        root = np.asarray(joints[arm]["head"], np.float64)[:2]
        bone = np.asarray(joints[arm]["tail"], np.float64)[:2] - root
        length = float(np.linalg.norm(bone))
        if length < 1e-6:
            continue
        u = bone / length
        sign = 1.0 if root[0] >= centre else -1.0
        inward = sign * np.array([u[1], -u[0]])          # across the arm, toward the body (down in a T-pose)
        rel = S[:, :2] - root
        along = rel @ u / length
        across = rel @ inward
        own = (H[:, a] > 0.5) & (along > 0.7) & (along < 0.95)
        if own.sum() < 20:
            continue
        radius = float(np.percentile(np.abs(across[own]), 90))
        body = np.clip((across - radius) / (FLANK_BAND * height), 0, 1)
        below = np.clip((root[1] - S[:, 1]) / (0.04 * height), 0, 1)
        moved = H[:, a] * (body * below).astype(np.float32)
        collar = names.index(f"{side}Shoulder") if f"{side}Shoulder" in names else c
        H[:, collar] += moved * FLANK_TO_COLLAR
        H[:, c] += moved * (1 - FLANK_TO_COLLAR)
        H[:, a] -= moved
        # the shoulder blades and the top of the chest: skin nearer the spine than the shoulder joint is never the upper
        # arm's (in a Mixamo rig it is the collarbone's and the chest's). Bone heat gave a bulky character's whole upper
        # back to the upper arms, so arms overhead (a handstand) swung both blades out into a flat plate.
        reach = sign * (float(joints[arm]["head"][0]) - centre)
        lateral = sign * (S[:, 0] - centre)
        inner = np.clip((reach - lateral) / (BLADE_BAND * height), 0, 1).astype(np.float32)
        moved = H[:, a] * inner
        H[:, collar] += moved * BLADE_TO_COLLAR
        H[:, c] += moved * (1 - BLADE_TO_COLLAR)
        H[:, a] -= moved


TORSO = ("Hips", "Spine", "Spine1", "Spine2", "Neck", "LeftShoulder", "RightShoulder")


def read_guide(path, names, count):
    """A learned rig's weights for the same model (rig_joints.py, Make-It-Animatable: trained on Mixamo characters), as
    a dense (vertices, bones) array in `names` order; None when the file is missing or was made for another model."""
    path = Path(path)
    info = path.with_suffix(".json")
    if not path.is_file() or not info.is_file():
        return None
    rig = json.loads(info.read_text())
    if rig.get("vertices") != count:
        return None
    data = np.fromfile(path, np.uint8).reshape(count, 8)
    order = {name: i for i, name in enumerate(names)}
    remap = np.array([order.get(name, -1) for name in rig["bones"]])
    G = np.zeros((count, len(names)), np.float32)
    idx, w = remap[data[:, :4].astype(int)], data[:, 4:].astype(np.float32) / 255.0
    ok = idx >= 0
    np.add.at(G, (np.repeat(np.arange(count), 4).reshape(count, 4)[ok], idx[ok]), w[ok])
    return G


def arm_cap(Wv, names, G, log=print):
    """Where the learned rig says the skin is the torso's, the upper arm may not take more than it gives. Bone heat
    alone gave a broad character's whole upper back to the upper arms (the shoulder joints sit inside the deltoids, and
    heat spreads from there), so arms overhead swung both shoulder blades out into a flat plate; the learned rig, like a
    Mixamo one, starts the arm at the deltoid and gives the blades to the chest and collarbones. Only the excess over
    its arm weight moves, scaled by how much of the vertex it calls torso (near the elbow, where the two skeletons'
    joints differ, nothing moves), to the torso bones in its proportions."""
    torso = [names.index(n) for n in TORSO if n in names]
    Gt = G[:, torso]
    share = Gt.sum(1)
    moved_total = 0.0
    for side in ("Left", "Right"):
        if f"{side}Arm" not in names:
            continue
        a = names.index(f"{side}Arm")
        excess = np.clip(Wv[:, a] - G[:, a], 0, None) * np.clip(share, 0, 1)
        Wv[:, a] -= excess
        split = Gt / np.maximum(share, 1e-6)[:, None]
        Wv[:, torso] += excess[:, None] * split
        moved_total += float(excess.sum())
    log(f"arm cap: {moved_total:.0f} vertex-weights moved from the upper arms to the torso (learned rig's limits)")
    return Wv


def leg_cap(Wv, names, G, log=print):
    """arm_cap for the legs: where the learned rig (Make-It-Animatable, trained on Mixamo characters, gowns included)
    calls the skin the hips' or the torso's, a thigh or shin may not take more than the learned rig gives it. Geometry
    alone can't tell a long skirt from the legs under it (Pixal3D models no legs under a gown, so the skirt IS the legs'
    nearest skin), and bone heat split the skirt between the two legs: it tore open between them in every stride."""
    body = [names.index(n) for n in TORSO if n in names]   # TORSO includes the hips
    Gb = G[:, body]
    share = Gb.sum(1)
    moved_total = 0.0
    for side in ("Left", "Right"):
        for part in ("UpLeg", "Leg"):
            if f"{side}{part}" not in names:
                continue
            b = names.index(f"{side}{part}")
            excess = np.clip(Wv[:, b] - G[:, b], 0, None) * np.clip(share, 0, 1)
            Wv[:, b] -= excess
            Wv[:, body] += excess[:, None] * (Gb / np.maximum(share, 1e-6)[:, None])
            moved_total += float(excess.sum())
    log(f"leg cap: {moved_total:.0f} vertex-weights moved from the legs to the hips/torso (learned rig's limits)")
    return Wv


def segment_distance(P, a, b):
    """Distance from each point of P to the segment a-b."""
    ab = b - a
    t = np.clip(((P - a) @ ab) / max(float(ab @ ab), 1e-12), 0.0, 1.0)
    return np.linalg.norm(P - (a + t[:, None] * ab), axis=1)


# Rules added 2026-11-13 while fixing Goku (fists fused to the hips). Benchmarked (scratch bench: Peach, Goku,
# Mr. Incredible; edge stretch in arms-up / arms-down / arms-forward / walk poses), none of them improved every body, and
# each made Princess Peach worse (her stretched edges doubled). Off until a rule beats the baseline on every benchmark
# body. See the memory note "rig benchmark".
RULES = {"hand_cap": False, "limb_gate": False, "forearm_split": False, "reach_gate": False, "leg_cap": False,
         "arm_reach": True, "head_final": True}
# arm_reach (2026-12-01, the elf's dress moved with her hands): reachability on the model's own surface. Benchmark: Goku
#   x2, Mr. Incredible, Mewtwo ok; Peach armsdown 2,319 -> 2,560 stretched edges (+10 %, the skirt no longer follows the
#   hands; posed renders look the same). Without the ARM_NEAR guard Goku's walk doubled (7.6k -> 15k).
# head_final (2026-12-01, the em680 elf's face bent in clips): rigid_head again after all smoothing. Head weight on the
#   lowest 0.03h of the face 0.61 -> 0.83. Benchmark (arm poses only, no neck turn): Mewtwo armsdown 833 -> 475,
#   armsfwd 2,097 -> 2,354 (renders show no tear); Goku, Mr. Incredible ok; Peach armsdown 2,560 -> 2,696.
# 2026-11-30, for an elf's long dress torn between the legs (run sheet-20261130-210536). Both OFF:
#  reach_gate (legs only): a limb bone keeps weight only where its own skin reaches along the surface without a detour.
#    Benchmark: Mewtwo better (armsdown 824 -> 353 stretched), the others unchanged; not filmed yet. It does nothing for
#    the elf: Pixal3D models no legs under a gown, so the skirt IS the legs' nearest skin (1,600 skin points per leg).
#    With the arms gated too, Peach's stretch doubled.
#  leg_cap: arm_cap for the legs, from the learned rig. Elf walk p99 stretch 6.96 -> 6.45, but Goku's walk went
#    7,618 -> 84,975 stretched edges and Peach's 17,056 -> 24,900. Rejected.
REACH_SKIN = 0.05    # of the height: a limb's own skin is within this of its bone
REACH_SLACK = 1.6    # a vertex is reachable when surface travel <= REACH_SLACK x straight distance + REACH_MARGIN
REACH_MARGIN = 0.04  # of the height
REACH_LIMBS = {"UpLeg": "Hips", "Leg": "Hips"}   # legs only: gating the arms doubled Peach's stretch (sleeves blend into a bodice)
GATE_TWO_WAY = False   # also take leg weight off arm-side skin (and give it to the arm)
LIMB_REACH = 0.12   # of the height: a limb's skin is within this of its bones (baggy trousers included)


def reach_gate(S, F, H, names, joints, height, log=print):
    """Reachability, on the closed surface: per limb bone, the surface travel (Dijkstra over the surface's edges) from
    that bone's own skin (within REACH_SKIN of it) to every point. Where travel is much longer than the straight-line
    distance to the bone, the point is across a gap or a garment from that limb (a skirt over the thigh, the torso
    against a fused arm), and the bone's weight there goes to the limb's root (hips, or that side's shoulder)."""
    from scipy.sparse.csgraph import dijkstra
    E = np.unique(np.sort(np.r_[F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]], axis=1), axis=0)
    length = np.linalg.norm(S[E[:, 0]] - S[E[:, 1]], axis=1)
    graph = coo_matrix((np.r_[length, length], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(len(S), len(S))).tocsr()
    moved = {}
    for b, name in enumerate(names):
        kind = next((k for k in ("ForeArm", "UpLeg", "Leg", "Arm") if name.endswith(k)), None)
        if kind not in REACH_LIMBS:
            continue
        if kind is None or name not in joints or not H[:, b].any():
            continue
        side = name[: -len(kind)]
        root = REACH_LIMBS[kind] if REACH_LIMBS[kind] == "Hips" else f"{side}{REACH_LIMBS[kind]}"
        if root not in names:
            continue
        straight = segment_distance(S, np.asarray(joints[name]["head"], np.float64), np.asarray(joints[name]["tail"], np.float64))
        skin = np.where(straight <= REACH_SKIN * height)[0]
        if not len(skin):
            skin = np.argsort(straight)[:8]   # a limb wholly inside a garment: its nearest surface points
        travel = dijkstra(graph, directed=False, indices=skin, min_only=True)
        far = (H[:, b] > 0) & (travel > REACH_SLACK * straight + REACH_MARGIN * height)
        log(f"reach gate {name}: heat on {int((H[:, b] > 0.05).sum())} points, skin {len(skin)}, "
            f"straight p50 {np.median(straight[H[:, b] > 0.05]) / height if (H[:, b] > 0.05).any() else 0:.3f}h, "
            f"travel p50 {np.median(travel[H[:, b] > 0.05]) / height if (H[:, b] > 0.05).any() else 0:.3f}h, gated {int(far.sum())}")
        if far.any():
            r = names.index(root)
            H[far, r] += H[far, b]
            moved[name] = float(H[far, b].sum())
            H[far, b] = 0.0
    log("reach gate: " + (", ".join(f"{n} {w:.0f}" for n, w in moved.items()) or "nothing") + " vertex-weights moved to the limb root")


ARM_SEED = 0.035     # of the height: an arm bone's own skin is within this of the bone, and nearer it than any other bone
ARM_SEED_BAND = 1.5  # ... and within this x the bone's nearest visible skin (a hand's skin is ~1 cm from it, a skirt 5 cm)
ARM_SLACK = 1.5
ARM_MARGIN = 0.03
ARM_RAMP = 0.05      # of the height: past that, the bone's weight fades out over this much extra travel (no seam)
ARM_COMPETE = 0.03   # of the height: an arm bone also gives up a vertex the body's own skin reaches this much sooner
ARM_NEAR = (0.06, 0.09)   # of the height: within the first the arm's blend is left alone (armpit, flank, a fist on the
                          # hip: gating there tore Goku's walk 7.6k -> 15k stretched edges); full gating past the second
BODY_BONES = ("Hips", "Spine", "UpLeg", "Leg")   # the skin an arm competes with (a hand fused to a skirt in the mesh)


def own_skin(P, tree, edge, joints, parts, candidates, samples=10):
    """The candidates the bone sees: the straight line from the bone to the point passes no other surface on the way.
    A skirt beside a hanging hand is near the hand's bones but behind the hand's own skin, so it is not the hand's."""
    if not len(candidates):
        return candidates
    X = P[candidates]
    best, foot = np.full(len(X), np.inf), np.zeros_like(X)
    for part in parts:
        a, b = np.asarray(joints[part]["head"], np.float64), np.asarray(joints[part]["tail"], np.float64)
        ab = b - a
        t = np.clip(((X - a) @ ab) / max(float(ab @ ab), 1e-12), 0, 1)
        c = a + t[:, None] * ab
        d = np.linalg.norm(X - c, axis=1)
        closer = d < best
        best[closer], foot[closer] = d[closer], c[closer]
    s = np.linspace(0.05, 0.8, samples)
    Q = foot[:, None, :] + s[None, :, None] * (X - foot)[:, None, :]
    gap, _ = tree.query(Q.reshape(-1, 3))
    # blocked: some sample on the way lies on other surface (within two edges), not counting the last stretch near X
    blocked = (gap.reshape(len(X), samples) < 2.0 * edge).any(1) & (best > 4.0 * edge)
    return candidates[~blocked]


def arm_reach(V, faces, Wv, names, joints, height, log=print):
    """Reachability on the model's own surface, for the arms. Every weight before this step is carried through space
    (bone heat on a closed shape that fuses a hanging hand to the dress, then the 12 nearest points), so a gown took
    hand and forearm weight wherever a cuff hung near it, and the skirt moved with the arms (the elf, 2026-12-01).
    Here an arm bone keeps weight on a vertex only where the surface leads there from the bone's own skin without a
    detour: travel along the welded surface <= ARM_SLACK x the straight distance + ARM_MARGIN. Pieces the bone's skin
    is not on (separate layers of a native Pixal3D model) keep what they have. Taken weight goes to the vertex's other
    bones; a vertex left with nothing takes its nearest non-arm bone."""
    from scipy.sparse.csgraph import connected_components, dijkstra
    t0 = time.time()
    _, inv = np.unique(np.round(V, 6), axis=0, return_inverse=True)
    inv = inv.ravel()
    n = int(inv.max()) + 1
    P = np.zeros((n, 3)); P[inv] = V
    Fw = inv[np.asarray(faces)]
    E = np.unique(np.sort(np.r_[Fw[:, [0, 1]], Fw[:, [1, 2]], Fw[:, [2, 0]]], axis=1), axis=0)
    E = E[E[:, 0] != E[:, 1]]
    L = np.linalg.norm(P[E[:, 0]] - P[E[:, 1]], axis=1)
    graph = coo_matrix((np.r_[L, L], (np.r_[E[:, 0], E[:, 1]], np.r_[E[:, 1], E[:, 0]])), shape=(n, n)).tocsr()
    _, comp = connected_components(graph, directed=False)
    W = np.zeros((n, Wv.shape[1]), np.float32)
    np.add.at(W, inv, Wv.astype(np.float32))
    W /= np.bincount(inv, minlength=n).astype(np.float32)[:, None]
    # each bone's straight distance: its segment, and a hand also its fingers
    segs = {b: [name] for b, name in enumerate(names) if name in joints}
    for b, name in enumerate(names):
        for side in ("Left", "Right"):
            if name.startswith(f"{side}Hand") and name != f"{side}Hand" and name in joints and f"{side}Hand" in names:
                segs[names.index(f"{side}Hand")].append(name)
                segs.pop(b, None)   # a finger is the hand here (the hands are rigid): it must not take the hand's skin
    dist = np.full((n, len(names)), np.inf)   # bones without a segment of their own (fingers) are never nearest
    for b, parts in segs.items():
        for part in parts:
            dist[:, b] = np.minimum(dist[:, b], segment_distance(P, np.asarray(joints[part]["head"], np.float64),
                                                                  np.asarray(joints[part]["tail"], np.float64)))
    nearest = np.argmin(dist, axis=1)
    tree, edge = cKDTree(P), float(np.median(L))
    arm = [b for b, name in enumerate(names) if name.endswith(("Arm", "ForeArm", "Hand")) and b in segs]
    reach = ARM_SLACK, ARM_MARGIN * height, ARM_RAMP * height
    report = []
    body = [b for b, name in enumerate(names) if b in segs and name.endswith(BODY_BONES)]
    body_seeds = np.concatenate([own_skin(P, tree, edge, joints, segs[b], np.where((nearest == b) & (dist[:, b] <= ARM_SEED * height))[0])
                                 for b in body] or [np.zeros(0, int)])
    body_travel = dijkstra(graph, directed=False, indices=np.unique(body_seeds), min_only=True) if len(body_seeds) else np.full(n, np.inf)
    for b in arm:
        has = W[:, b] > 1e-4
        seeds = own_skin(P, tree, edge, joints, segs[b], np.where((nearest == b) & (dist[:, b] <= ARM_SEED * height))[0])
        if len(seeds):
            seeds = seeds[dist[seeds, b] <= ARM_SEED_BAND * max(float(np.percentile(dist[seeds, b], 10)), 2.0 * edge)]
        if not has.any() or not len(seeds):
            continue
        travel = dijkstra(graph, directed=False, indices=seeds, min_only=True,
                          limit=reach[0] * float(dist[has, b].max()) + reach[1] + reach[2])
        mine = np.isin(comp, np.unique(comp[seeds]))
        excess = np.maximum(travel - (reach[0] * dist[:, b] + reach[1]),   # a detour: across a gap or a garment
                            travel - body_travel - ARM_COMPETE * height)       # the body's own skin is clearly nearer
        guard = np.clip((dist[:, b] / height - ARM_NEAR[0]) / (ARM_NEAR[1] - ARM_NEAR[0]), 0.0, 1.0)
        keep = np.where(mine & has, 1.0 - guard * (1.0 - np.clip(1.0 - excess / reach[2], 0.0, 1.0)), 1.0)
        taken = W[:, b] * (1.0 - keep)
        if taken.sum() > 0:
            W[:, b] -= taken
            report.append(f"{names[b]} {int((keep < 1).sum())} vertices ({float(taken.sum()):.0f} weight)")
    total = W.sum(1)
    empty = total < 1e-6
    if empty.any():
        body = np.array([b not in arm for b in range(len(names))])
        W[empty, np.argmin(np.where(body, dist[empty], np.inf), axis=1)] = 1.0
    W /= np.maximum(W.sum(1, keepdims=True), 1e-12)
    log(f"arm reach: {', '.join(report) or 'nothing gated'}, {time.time() - t0:.1f}s")
    return W[inv]


def limb_gate(V, Wv, names, joints, log=print):
    """Arms and legs never share a vertex across the gap between them. A vertex nearer a leg or hip bone than to any
    arm bone takes no arm weight, and a vertex nearer an arm bone than to any leg or hip bone takes no leg weight; what
    is taken moves to that vertex's nearest bone on its own side. Heat spreads over the surface, and on a character
    drawn with its fists against its thighs the fist and the trousers are one fused surface: the wrist then reached the
    leg ("the closest bone to that leg vertex is the leg bone"). The caps above only scale that down; this forbids it."""
    # Only the forearms/hands against the legs proper. The upper arm and the hips bone are left out: the hips bone runs
    # up into the waist, and an upper arm legitimately blends into a bodice or a puffed sleeve there (gating them tore
    # Princess Peach's torso when she lifted her arms).
    arm = [i for i, n in enumerate(names) if ("ForeArm" in n or "Hand" in n) and n in joints]
    leg = [i for i, n in enumerate(names) if any(k in n for k in ("UpLeg", "Leg", "Foot", "ToeBase")) and n in joints]
    if not arm or not leg:
        return Wv
    P = np.asarray(V, np.float64)
    def nearest(ids):
        D = np.stack([segment_distance(P, np.asarray(joints[names[i]]["head"], np.float64),
                                       np.asarray(joints[names[i]]["tail"], np.float64)) for i in ids], 1)
        return D.min(1), np.asarray(ids)[D.argmin(1)]
    d_arm, near_arm = nearest(arm)
    d_leg, near_leg = nearest(leg)
    # Only where a limb actually is: within LIMB_REACH of the body's height from that limb's bones. A part far from both
    # (Mewtwo's tail, which follows the hips) can sit a little nearer an arm bone than the short hip bone, and must stay
    # with the hips.
    reach = LIMB_REACH * float(np.ptp(P[:, 1]))
    leg_side = (d_leg < d_arm) & (d_leg < reach)
    arm_side = (d_arm <= d_leg) & (d_arm < reach)
    rows = np.arange(len(P))
    moved = 0.0
    passes = [(leg_side, arm, near_leg)] + ([(arm_side, leg, near_arm)] if GATE_TWO_WAY else [])
    for side_rows, take, give in passes:
        lost = Wv[np.ix_(side_rows, take)].sum(1)
        if not lost.any():
            continue
        Wv[np.ix_(side_rows, take)] = 0.0
        Wv[rows[side_rows], give[side_rows]] += lost
        moved += float(lost.sum())
    log(f"limb gate: {moved:.0f} vertex-weights kept off the wrong limb (arm weight on the legs, leg weight on the arms)")
    return Wv


def forearm_split(Wv, names, log=print):
    """Below the elbow a vertex is either the arm's or the body's, never a blend of the two. Where a character's fist
    rested against its hip or belt, the model is one fused surface, and the smoothing passes leave a band of skin half
    hand, half hip: lifting the hand pulls that band out into a sheet hanging from the wrist (Goku's Angry). So each
    vertex with forearm or hand weight and next to no upper-arm weight (the elbow keeps its blend) goes wholly to the arm
    when the forearm and hand hold at least half of it, else wholly to the body. Blends inside the arm (elbow, wrist,
    fingers) are untouched; only the arm-to-body blend is cut, so a fused join tears cleanly instead of stretching."""
    moved = 0.0
    for side in ("Left", "Right"):
        lower = [i for i, n in enumerate(names) if n == f"{side}ForeArm" or n.startswith(f"{side}Hand")]
        if not lower or f"{side}Arm" not in names:
            continue
        chain = lower + [names.index(f"{side}Arm")]
        rest = [i for i in range(len(names)) if i not in chain]
        low = Wv[:, lower].sum(1)
        upper = Wv[:, names.index(f"{side}Arm")]
        body = Wv[:, rest].sum(1)
        mixed = (low > 1e-4) & (body > 1e-4) & (upper < 0.1)
        to_arm = mixed & (low >= body)
        to_body = mixed & ~to_arm
        moved += float(body[to_arm].sum() + low[to_body].sum())
        # to the arm: drop the body's share, keep the arm's own blend
        Wv[np.ix_(to_arm, rest)] = 0.0
        # to the body: drop the arm chain's share, keep the body's own blend
        Wv[np.ix_(to_body, chain)] = 0.0
    total = Wv.sum(1, keepdims=True)
    Wv = Wv / np.maximum(total, 1e-8)
    log(f"forearm split: {moved:.0f} vertex-weights of arm-to-body blend cut (a fused fist tears free instead of stretching)")
    return Wv


def hand_cap(Wv, names, G, log=print):
    """Where the learned rig says the skin is the body's (torso, hips or legs), the forearms and hands may not take more
    than it gives. A character drawn with its arms against its sides (arms down, not an A-pose) comes out of the 3D step
    as one solid piece, forearm fused to the ribs and fist fused to the trousers, and bone heat then spreads the arm over
    that join: the trousers swing with the hands, and lifting the arm stretches a sheet of skin off the body. The learned
    rig (trained on Mixamo characters) keeps them apart. Only the excess over its forearm + hand weight moves, scaled by
    how much of the vertex it calls body, to the body bones in its proportions."""
    arm_bones = {i for i, n in enumerate(names) if any(k in n for k in ("Arm", "Hand"))}   # Arm, ForeArm, Hand*
    body = [i for i in range(len(names)) if i not in arm_bones]
    if not body:
        return Wv
    Gb = G[:, body]
    share = np.clip(Gb.sum(1), 0, 1)
    split = Gb / np.maximum(Gb.sum(1), 1e-6)[:, None]
    moved_total = 0.0
    for side in ("Left", "Right"):
        chain = [i for i, n in enumerate(names) if n == f"{side}ForeArm" or n.startswith(f"{side}Hand")]
        if not chain:
            continue
        have = Wv[:, chain].sum(1)
        excess = np.clip(have - G[:, chain].sum(1), 0, None) * share
        keep = 1.0 - excess / np.maximum(have, 1e-6)
        Wv[:, chain] *= keep[:, None]
        Wv[:, body] += excess[:, None] * split
        moved_total += float(excess.sum())
    log(f"hand cap: {moved_total:.0f} vertex-weights moved from the forearms and hands to the body (learned rig's limits)")
    return Wv


def smooth_on_model(V, faces, Wv, passes=MODEL_PASSES):
    """Average the weights over the model's own surface (vertices at the same position, the texture seams, welded
    first). The weights arrive from a coarser closed shape, and that interpolation leaves vertex-to-vertex noise: 1 % of
    vertices moved more than a triangle edge away from their neighbours in a pose, which crumples the skin."""
    if faces is None or not passes:
        return Wv
    _, inv = np.unique(np.round(V, 6), axis=0, return_inverse=True)
    inv = inv.ravel()
    n = int(inv.max()) + 1
    Fw = inv[np.asarray(faces)]
    e = np.unique(np.sort(np.r_[Fw[:, [0, 1]], Fw[:, [1, 2]], Fw[:, [2, 0]]], axis=1), axis=0)
    adj = coo_matrix((np.ones(2 * len(e), np.float32), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    deg = np.asarray(adj.sum(1)).ravel() + 1.0
    count = np.bincount(inv, minlength=n).astype(np.float32)
    S = np.zeros((n, Wv.shape[1]), np.float32)
    np.add.at(S, inv, Wv.astype(np.float32))
    S /= count[:, None]
    for _ in range(passes):
        S = (S + adj @ S) / deg[:, None]
    return S[inv]


def top_four(Wv):
    """At most 4 bones per vertex (all a GLB skin holds), chosen so the weights stay continuous over the surface: every
    weight is reduced by the vertex's 5th-largest and clamped at 0, so a bone fades to nothing before it drops out.
    (Keeping the 4 largest and renormalising makes neighbouring vertices keep different sets where 6-8 bones overlap,
    the chest and pelvis, and each jumps its own way: the skin crumples triangle by triangle.)"""
    Wv = np.asarray(Wv, np.float32)
    fifth = -np.partition(-Wv, INFLUENCES, axis=1)[:, INFLUENCES]
    Wc = np.clip(Wv - fifth[:, None], 0, None)
    bones = np.argsort(-Wc, axis=1)[:, :INFLUENCES]
    weights = np.take_along_axis(Wc, bones, axis=1)
    weights /= np.maximum(weights.sum(1, keepdims=True), 1e-12)
    return bones, weights


def write(path, bones, weights):
    Path(path).write_bytes(np.concatenate([bones, weights], axis=1).tobytes())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model"); ap.add_argument("shape"); ap.add_argument("joints"); ap.add_argument("out")
    ap.add_argument("--pitch", type=float, default=0.012)
    ap.add_argument("--tau", type=float, default=0.035)
    a = ap.parse_args()
    rig = json.loads(Path(a.joints).read_text())
    model = trimesh.load(a.model, force="mesh", process=False)
    V = np.asarray(model.vertices)
    assert len(V) == rig["vertices"], f"the model has {len(V)} vertices, the rig {rig['vertices']}"
    bones, weights = compute(V, trimesh.load(a.shape, force="mesh"), rig["bones"], rig["joints"], a.pitch, a.tau)
    write(a.out, bones, weights)


if __name__ == "__main__":
    main()
