"""Blend the skin weights across the crotch, so the legs can move apart without tearing the surface between them.

The predicted weights give every vertex below the hips to one leg or the other (rig_joints.py also stops any vertex
mixing left and right limbs), so across the crotch a vertex fully on the left leg sits next to one fully on the right.
When the legs spread, the one row of triangles between them takes all the stretch: a long smeared strip under the
crotch. This finds that seam, and over the surface near it (out to BAND, measured along the surface) smooths the leg
and hip weights into a gradient, with the middle partly following the hips, so the stretch spreads over many triangles.
Vertices further away keep their weights exactly.
"""
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

BAND = 0.5      # how far from the seam the blend reaches, as a fraction of the distance between the two hip joints
ITERATIONS = 60
HIPS_SHARE = 0.5  # at the seam itself, this much of the leg weight moves to the hips


def blend(vertices, faces, weights, names, joints):
    """weights: (V, len(names)) dense. joints: {name: {"head": xyz}}. Returns new weights and a short report."""
    V = len(vertices)
    left = np.array([n in ("LeftUpLeg", "LeftLeg", "LeftFoot", "LeftToeBase") for n in names])
    right = np.array([n in ("RightUpLeg", "RightLeg", "RightFoot", "RightToeBase") for n in names])
    hips = names.index("Hips")
    lh, rh = np.array(joints["LeftUpLeg"]["head"]), np.array(joints["RightUpLeg"]["head"])
    knee = min(joints["LeftLeg"]["head"][1], joints["RightLeg"]["head"][1])
    spacing = float(np.linalg.norm(lh - rh))
    # Join vertices split along UV seams, so the surface is one connected graph.
    _, same = np.unique(np.round(vertices / (1e-4 * spacing)).astype(np.int64), axis=0, return_inverse=True)
    same = same.reshape(-1)
    n = same.max() + 1
    pos = np.zeros((n, 3)); pos[same] = vertices
    W = np.zeros((n, weights.shape[1])); np.add.at(W, same, weights); W /= np.bincount(same, minlength=n)[:, None]
    f = same[faces]
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    e = np.unique(np.sort(e, axis=1), axis=0)
    e = e[e[:, 0] != e[:, 1]]
    length = np.linalg.norm(pos[e[:, 0]] - pos[e[:, 1]], axis=1)
    # The seam: edges between the hips and the knees whose ends belong to different legs.
    side = np.where(W[:, left].sum(1) > W[:, right].sum(1), 1, -1)
    legs = (W[:, left] + W[:, right]).sum(1) > 0.5
    zone = (pos[:, 1] < max(lh[1], rh[1]) + 0.1 * spacing) & (pos[:, 1] > knee)
    seam_edges = e[(side[e[:, 0]] != side[e[:, 1]]) & legs[e[:, 0]] & legs[e[:, 1]] & zone[e[:, 0]] & zone[e[:, 1]]]
    if not len(seam_edges):
        return weights, {"seam_vertices": 0}
    seam = np.unique(seam_edges)
    graph = coo_matrix((np.r_[length, length], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    band = BAND * spacing
    dist = dijkstra(graph, indices=seam, min_only=True, limit=band * 1.01)
    inside = np.isfinite(dist) & (dist < band) & zone
    # Only leg and hip weights take part; anything else a vertex has (a hand resting on a thigh) stays as it is.
    group = left | right
    group[hips] = True
    keep = 1 - np.clip(dist / band, 0, 1)            # 1 at the seam, 0 at the edge of the band
    keep[~inside] = 0
    # Laplacian smoothing of the group's weights, inside the band, edges of the band held fixed.
    adj = coo_matrix((np.ones(2 * len(e)), (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(n, n)).tocsr()
    deg = np.asarray(adj.sum(1)).ravel()
    G = W[:, group].copy()
    total = G.sum(1, keepdims=True)
    a = keep[:, None]
    for _ in range(ITERATIONS):
        G = (1 - a) * G + a * (adj @ G) / np.maximum(deg, 1)[:, None]
    G *= total / np.maximum(G.sum(1, keepdims=True), 1e-9)
    # Part of the leg weight at the seam moves to the hips, so the middle of the crotch follows the body.
    gnames = [nm for nm, g in zip(names, group) if g]
    hi = gnames.index("Hips")
    s = (HIPS_SHARE * keep ** 2)[:, None]
    legs_part = G.copy(); legs_part[:, hi] = 0
    G = G - s * legs_part
    G[:, hi] += (s[:, 0] * legs_part.sum(1))
    W2 = W.copy(); W2[:, group] = np.where(inside[:, None], G, W[:, group])
    out = weights.copy()
    changed = inside[same]
    out[changed] = W2[same][changed]
    return out, {"seam_vertices": int(len(seam)), "blended_vertices": int(changed.sum())}
