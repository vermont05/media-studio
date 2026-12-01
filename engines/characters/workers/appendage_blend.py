"""Give non-humanoid appendages (tails, plumes, hovers) rigid pelvis weight, so limbs stop dragging them.

The weight model knows the 52 humanoid bones and nothing else: a tail gets the nearest leg's weight. When the leg
swings, the tail — a long blade of triangles welded to the thigh, often passing beside the feet — twists and
stretches with it. A tail is not a limb: it hangs off the pelvis, so it should follow the hips rigidly.

This flags vertices the humanoid skeleton does not explain. Work in the hips frame (same construction as
dataset_mixamo.get_hips_transform: origin at the hips, +X right-to-left, +Z face-forward), and flag vertices that
are behind the body's back line (z < -BEHIND * hip spacing), at or below the waist, and either
  - carrying humanoid body weight (leg, hip, spine): a tail welded to a leg, the damaged case, or
  - farther from every bone segment than 2.5x the local limb thickness (0.4 * bone length): an appendage of
    geometry the skeleton has no bone for.
Humans are untouched by construction: nothing of a human's (legs, buttocks, hair, capes) sits that far behind the
hips at waist height; on the human runs this flags nothing.

Flagged vertices become pure Hips. Around the flag, over a band BAND wide measured along the surface, weights ramp
into Hips so the appendage joins the body without a crease at its root. Vertices in the band keep whatever weight
the blend doesn't move (a hand resting on the tail's root).
"""
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

BEHIND = 2.0   # how far behind the hips (in hip spacings) an appendage must hang to count
BELOW = 0.6    # vertices at or below this (in hip spacings) above the hip joints; keeps the flag out of the torso
FAR = 2.5      # times the local limb thickness (0.4 * bone length) that counts as "no bone explains this"
BODY_SHARE = 0.3
BAND = 0.45    # width of the blend band at the appendage's root, in hip spacings


def blend(vertices, faces, weights, names, joints):
    """weights: (V, len(names)) dense. joints: {name: {"head": xyz, "tail": xyz}}. Returns new weights and a short report."""
    V = len(vertices)
    hips = names.index("Hips")
    h = np.asarray(joints["Hips"]["head"], dtype=np.float64)
    ru = np.asarray(joints["RightUpLeg"]["head"], dtype=np.float64)
    lu = np.asarray(joints["LeftUpLeg"]["head"], dtype=np.float64)
    z = np.cross(ru - h, lu - h)
    z /= np.linalg.norm(z)                      # face forward
    x = lu - ru
    x = x - (x @ z) * z
    x /= np.linalg.norm(x)                      # right to left
    y = np.cross(z, x)
    P = (np.asarray(vertices, dtype=np.float64) - h) @ np.stack([x, y, z]).T
    spacing = float(np.linalg.norm(lu - ru))

    def seg_dist(P, A, B):
        AB = B - A
        t = np.clip(((P - A) @ AB) / max(AB @ AB, 1e-12), 0, 1)
        return np.linalg.norm(P - (A + t[:, None] * AB), axis=1)

    excess = np.full(V, np.inf)
    for name in names:
        a = np.asarray(joints[name]["head"], dtype=np.float64)
        b = np.asarray(joints[name]["tail"], dtype=np.float64)
        radius = 0.4 * max(float(np.linalg.norm(b - a)), 1e-6)
        excess = np.minimum(excess, seg_dist(P, a, b) / radius)
    body = np.array([n.endswith(("UpLeg", "Leg", "Foot", "ToeBase")) or n in ("Hips", "Spine", "Spine1", "Spine2") for n in names])
    bodyw = weights[:, body].sum(1)
    flag = (P[:, 2] < -BEHIND * spacing) & (P[:, 1] < BELOW * spacing) & ((bodyw > BODY_SHARE) | (excess > FAR))
    if not flag.any():
        return weights, {"appendage_vertices": 0, "blended_vertices": 0}

    out = weights.copy()
    out[flag] = 0.0
    out[flag, hips] = 1.0
    # Blend band: geodesic distance from the flag along the mesh, ramped to Hips at the flag and back to the
    # original weights at the outer edge, so the tail root meets the pelvis with no seam.
    e = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    e = np.unique(np.sort(e, axis=1), axis=0)
    e = e[e[:, 0] != e[:, 1]]
    length = np.linalg.norm(vertices[e[:, 0]] - vertices[e[:, 1]], axis=1)
    graph = coo_matrix((np.r_[length, length], (np.r_[e[:, 0], e[:, 1]], np.r_[e[:, 1], e[:, 0]])), shape=(V, V)).tocsr()
    band = BAND * spacing
    dist = dijkstra(graph, indices=np.nonzero(flag)[0], directed=False, limit=band * 1.01, min_only=True)
    inside = np.isfinite(dist) & ~flag
    t = 1.0 - np.clip(dist / band, 0.0, 1.0)
    t = t * t * (3 - 2 * t)                     # smoothstep: flat slope at both ends
    keep = t[:, None]
    onehot = np.zeros((1, len(names))); onehot[0, hips] = 1.0
    blended = (1 - keep) * out + keep * onehot
    blended *= out.sum(1, keepdims=True) / np.maximum(blended.sum(1, keepdims=True), 1e-9)
    out = np.where(inside[:, None], blended, out)
    return out, {"appendage_vertices": int(flag.sum()), "blended_vertices": int(inside.sum())}
