"""Fit a MANO hand to a character's generated hand, for hands_template.py --source mano.

MANO (https://mano.is.tue.mpg.de) is licensed for non-commercial research only. Its models are read from
~/src/mano/mano_{left,right}.npz (converted from the official .pkl files; no chumpy needed).

The fit, per hand: start from the hand's frame (wrist to the far end of the generated hand, palm side from the predicted
index and pinky knuckles), then optimise MANO's pose (12 PCA components), shape (10), rotation, position and a per-axis
scale so its surface matches the generated hand's surface (both directions of a chamfer distance), with the wrist held near
the predicted wrist and gentle priors on pose and shape.
"""
from pathlib import Path

import os
import numpy as np
import torch
import trimesh

MANO_DIR = Path(os.environ.get("TURNAROUND_MANO_DIR", Path.home() / "src/mano"))
PCA = 12
TIPS = [745, 317, 444, 556, 673]  # fingertip vertices: thumb, index, middle, ring, pinky
# MANO's 16 joints by Mixamo bone: 0 is the wrist, then three per finger in MANO's order (index, middle, pinky, ring, thumb).
BONES = ["Hand"] + [f"Hand{f}{k}" for f in ("Index", "Middle", "Pinky", "Ring", "Thumb") for k in (1, 2, 3)]
OPEN = 0.006 # pull toward a flat, open hand (all finger rotations zero); MANO's mean pose is already half-curled


def load(side):
    d = np.load(MANO_DIR / f"mano_{side.lower()}.npz")
    t = {k: torch.tensor(d[k], dtype=torch.float32) for k in ("v_template", "shapedirs", "posedirs", "J_regressor", "weights", "hands_components", "hands_mean")}
    t["parents"] = d["kintree_table"][0].astype(int)
    t["faces"] = d["f"].astype(np.int64)
    return t


def rodrigues(r):
    """Axis-angle (..., 3) to rotation matrices (..., 3, 3)."""
    angle = torch.linalg.norm(r, dim=-1, keepdim=True).clamp_min(1e-8)
    k = r / angle
    K = torch.zeros(r.shape[:-1] + (3, 3), device=r.device)
    K[..., 0, 1], K[..., 0, 2], K[..., 1, 0] = -k[..., 2], k[..., 1], k[..., 2]
    K[..., 1, 2], K[..., 2, 0], K[..., 2, 1] = -k[..., 0], -k[..., 1], k[..., 0]
    a = angle[..., None]
    return torch.eye(3, device=r.device) + torch.sin(a) * K + (1 - torch.cos(a)) * K @ K


def forward(m, pca, betas, extra=None):
    """MANO in its own frame: vertices (778, 3) and joints (16, 3). `extra` (45 values) is added to the finger pose."""
    pose = m["hands_mean"] + pca @ m["hands_components"][:PCA]          # 45 finger values
    if extra is not None:
        pose = pose + extra
    rots = rodrigues(torch.cat([torch.zeros(3), pose]).view(16, 3))     # wrist turn is applied outside
    v = m["v_template"] + m["shapedirs"] @ betas
    J = m["J_regressor"] @ v
    v = v + m["posedirs"] @ (rots[1:] - torch.eye(3)).reshape(-1)
    G = [None] * 16
    for i in range(16):
        T = torch.eye(4); T[:3, :3] = rots[i]
        T[:3, 3] = J[i] - (J[m["parents"][i]] if i else 0)
        G[i] = T if i == 0 else G[m["parents"][i]] @ T
    G = torch.stack(G)
    joints = G[:, :3, 3]
    R = G[:, :3, :3]
    t = G[:, :3, 3] - (R @ J[..., None])[..., 0]                         # move each joint's frame to the rest-pose origin
    skin_R = torch.einsum("vk,kij->vij", m["weights"], R)
    skin_t = m["weights"] @ t
    return (skin_R @ v[..., None])[..., 0] + skin_t, joints



def frame(forward_dir, across):
    x = forward_dir / np.linalg.norm(forward_dir)
    z = np.cross(x, across); z /= np.linalg.norm(z)
    return np.stack([x, np.cross(z, x), z], axis=1)


def chamfer(a, b):
    d = torch.cdist(a, b)
    return d.min(dim=1).values.mean() + d.min(dim=0).values.mean()


def fit(side, J, body, steps=0, curl=0.35, spread=0.0, fingers=5, wrist=1.0, offset=0.0):
    """Try the hand both ways round about its long axis (MANO's left and right models run index-to-pinky in opposite
    directions relative to the palm) and keep the one whose thumb lands where the character's predicted thumb is, so
    both palms face the way they were drawn."""
    best = None
    for flip in (False, True):
        # Twice: the first fit finds how far up the forearm the hand ends up (see `shift`), the second sizes its wrist
        # from the forearm there, where the two actually meet.
        _, first = _fit(side, J, body, steps, curl, flip, spread, fingers, wrist, offset=offset)
        mesh, report = _fit(side, J, body, steps, curl, flip, spread, fingers, wrist, ring_at=first["shift"], offset=offset)
        if best is None or report["thumb_error"] < best[1]["thumb_error"]:
            best = (mesh, dict(report, flipped=flip))
    return best


def spread_pose(m, curl, spread, fingers):
    """Extra finger pose that fans the fingers apart by `spread` degrees each side of the middle finger (the pinky twice
    as far), turning each finger at its base knuckle about the palm's normal. Keeps thick fingers from growing together."""
    extra = torch.zeros(45)
    if not spread:
        return extra
    with torch.no_grad():
        v, j = forward(m, -(1 - curl) * m["hands_mean"] @ torch.linalg.pinv(m["hands_components"][:PCA]), torch.zeros(10))
    v, j = v.numpy(), j.numpy()
    normal = frame(j[4] - j[0], j[1] - j[7])[:, 2]
    a = np.radians(spread)
    fans = {1: (TIPS[1], a), 10: (TIPS[3], a)}                 # index, ring
    if fingers == 5:
        fans[7] = (TIPS[4], 2 * a)                             # pinky
    for joint, (tip, angle) in fans.items():
        away = j[joint] - j[4]
        turn = np.sign(np.cross(normal, v[tip] - j[joint]) @ away)   # the direction that moves this fingertip away from the middle
        extra[(joint - 1) * 3:(joint - 1) * 3 + 3] = torch.tensor(turn * angle * normal, dtype=torch.float32)
    return extra


def waist(body, wrist, fore_dir, fore_len):
    """Where the arm is narrowest near the wrist joint (the real wrist, where a wristband sits), as a distance along
    the forearm from the joint: girth (width + depth) of the arm's cross-sections, lightly smoothed, at its minimum."""
    ts = np.linspace(-0.35, 0.1, 46) * fore_len
    girth = []
    for t in ts:
        p = wrist + fore_dir * t
        sec = body.section(plane_origin=p, plane_normal=fore_dir)
        if sec is None:
            girth.append(np.inf); continue
        loop = min((np.asarray(l) for l in sec.discrete), key=lambda l: np.linalg.norm(l.mean(axis=0) - p))
        c = loop - loop.mean(axis=0); u = np.linalg.svd(c, full_matrices=False)[2]
        girth.append(np.ptp(c @ u[0]) + np.ptp(c @ u[1]))
    g = np.array(girth)
    g = np.array([np.median(g[max(i - 1, 0):i + 2]) for i in range(len(g))])
    return float(ts[int(np.argmin(g))])


def _fit(side, J, body, steps, curl, flip, spread=0.0, fingers=5, wrist_scale=1.0, ring_at=0.0, offset=0.0):
    """steps=0 (default): no optimisation. MANO is posed relaxed (`curl` of its mean pose), lined up with the hand's frame
    and stretched along each axis to fill the generated hand's extent, the approach that placed hands reliably.
    steps>0 additionally optimises against the generated surface, which tends to wander on chunky cartoon hands."""
    """A MANO hand fitted to the character's `side` ("Left"/"Right") hand. Returns (trimesh, report)."""
    m = load(side)
    extra = spread_pose(m, curl, spread, fingers)
    wrist = np.array(J[f"{side}Hand"]["head"]); knuckle = np.array(J[f"{side}HandMiddle1"]["head"])
    across = np.array(J[f"{side}HandIndex1"]["head"]) - np.array(J[f"{side}HandPinky1"]["head"])
    axis0 = (knuckle - wrist) / np.linalg.norm(knuckle - wrist); length0 = np.linalg.norm(knuckle - wrist)
    P = body.sample(400000, seed=0)
    rel = P - wrist; t = rel @ axis0
    r = np.linalg.norm(rel - np.outer(t, axis0), axis=1)
    own = P[(t > 0) & (t < length0 * 4) & (r < length0 * 1.6)]
    tt = (own - wrist) @ axis0
    # Line the hand up with the forearm, not with the generated hand (whose direction is often a little off): straight out
    # of the forearm, with the knuckle line along the forearm's wide side (the flat of the wrist), which the predicted
    # index-to-pinky direction only decides the sign of.
    fore = wrist - np.array(J[f"{side}ForeArm"]["head"])
    fore_dir = fore / np.linalg.norm(fore)
    origin = wrist - fore_dir * 0.3 * np.linalg.norm(fore)
    sec = body.section(plane_origin=origin, plane_normal=fore_dir)
    wide = across
    if sec is not None:
        loop = min((np.asarray(l) for l in sec.discrete), key=lambda l: np.linalg.norm(l.mean(axis=0) - origin))
        wide = np.linalg.svd(loop - loop.mean(axis=0), full_matrices=False)[2][0]
        wide = wide * np.sign(wide @ across)
    F_t = frame(fore_dir, -wide if flip else wide)
    target = torch.tensor(own[np.random.default_rng(0).choice(len(own), min(3000, len(own)), replace=False)], dtype=torch.float32)

    with torch.no_grad():
        v0, j0 = forward(m, -(1 - curl) * m["hands_mean"] @ torch.linalg.pinv(m["hands_components"][:PCA]), torch.zeros(10), extra)
    # MANO's own hand frame: wrist to middle-finger base, index base to pinky base (joints 0, 4, 1, 7).
    F_m = frame((j0[4] - j0[0]).numpy(), (j0[1] - j0[7]).numpy())
    R0 = F_t @ F_m.T
    # Size from the wrist: slice the body and MANO with a plane at the wrist and match the two outlines' width and depth.
    def ring(mesh_v, mesh_f, origin, normal, axes, near_point):
        sec = trimesh.Trimesh(mesh_v, mesh_f, process=False).section(plane_origin=origin, plane_normal=normal)
        if sec is None:
            return None
        loops = [np.asarray(l) for l in sec.discrete]
        loop = min(loops, key=lambda l: np.linalg.norm(l.mean(axis=0) - near_point))      # the arm's ring, not other body parts
        c = (loop - origin) @ axes
        return c[:, 1:].max(axis=0) - c[:, 1:].min(axis=0), (c[:, 1:].max(axis=0) + c[:, 1:].min(axis=0)) / 2
    ring_origin = wrist + fore_dir * ring_at                                              # where MANO's wrist will sit
    body_ring = ring(body.vertices, body.faces, ring_origin, F_t[:, 0], F_t, ring_origin)
    mv = (v0 - j0[0]).numpy() @ F_m
    m_origin = j0[0].numpy() + F_m[:, 0] * 0.06 * mv[:, 0].max()                       # just past MANO's open wrist edge
    mano_ring = ring(v0.numpy(), m["faces"], m_origin, F_m[:, 0], F_m, m_origin)
    if body_ring is None or mano_ring is None:
        raise RuntimeError("could not slice the wrist")
    k_wrist2 = body_ring[0] / np.maximum(mano_ring[0], 1e-6)                            # what the wrist opening needs, across and deep
    k_wrist = float(np.mean(k_wrist2))
    # The hand's own size: the generated hand's length past the wrist against MANO's.
    cv = (own - wrist) @ F_t
    # Measured from the arm's narrowest point, where the new hand will start, so it reaches as far as the drawn one.
    t_waist = waist(body, wrist, fore_dir, np.linalg.norm(fore))
    k_len = float((np.percentile(cv[:, 0], 98) - min(t_waist, 0.0)) / max(mv[:, 0].max(), 1e-6))
    # A cartoon wrist is often as wide as its hand, so the two can disagree a lot. Use their geometric mean for the hand,
    # and widen only the last bit at the wrist (at most 40% more) so the join closes.
    k_hand = float(np.sqrt(k_wrist * k_len))
    # Match the wrist's width and depth separately (a cartoon wrist is often much deeper than MANO's flat one, which left
    # a pinch at the join), each at most 80% more than the hand's own scale.
    k_wrist2 = np.minimum(k_wrist2, k_hand * 1.8) * wrist_scale                         # wrist_scale: the user's adjustment
    k_wrist = float(np.mean(k_wrist2))
    taper = 0.25 * mv[:, 0].max()
    taper_from = 0.06 * mv[:, 0].max()                                                    # the measured ring: full wrist size up to there
    s3 = np.array([k_hand, k_hand, k_hand])
    centre_t = np.r_[0.0, body_ring[1]]
    centre_m = np.r_[0.0, mano_ring[1] + ((m_origin - j0[0].numpy()) @ F_m)[1:]]
    s0 = float(s3[0])

    # start from the flat hand: the PCA coefficients that cancel MANO's mean pose as closely as possible
    flat = -(1 - curl) * m["hands_mean"] @ torch.linalg.pinv(m["hands_components"][:PCA])
    pca = flat.clone().requires_grad_(True)
    betas = torch.zeros(10, requires_grad=True)
    rot = torch.zeros(3, requires_grad=True)                     # correction on top of R0
    trans = torch.zeros(3, requires_grad=True)
    log_scale = torch.tensor(np.log(s3), dtype=torch.float32, requires_grad=True)  # along, across, palm normal
    R0t = torch.tensor(R0, dtype=torch.float32); Ft = torch.tensor(F_t, dtype=torch.float32); wt = torch.tensor(wrist, dtype=torch.float32)
    opt = torch.optim.Adam([pca, betas, rot, trans, log_scale], lr=0.02)

    Fm = torch.tensor(F_m, dtype=torch.float32)

    def place(v, j):
        local = (v - j[0]) @ Fm                                   # MANO in its own hand axes (length, across, palm normal)
        along = local[:, :1]
        blend = ((along - taper_from) / taper).clamp(0, 1)                                   # 0 at the wrist ring, 1 from mid-palm on
        kw = torch.tensor(k_wrist2, dtype=torch.float32)
        side = kw + (torch.exp(log_scale[1:]) - kw) * blend                                   # widen only near the wrist
        local = local - torch.tensor(centre_m, dtype=torch.float32)
        local = torch.cat([local[:, :1] * torch.exp(log_scale[:1]), local[:, 1:] * side], dim=1) + torch.tensor(centre_t, dtype=torch.float32)
        world = local @ Ft.T                                      # the same axes on the character's hand
        return (rodrigues(rot) @ world.T).T + wt + trans

    for step in range(steps):
        v, j = forward(m, pca, betas, extra)
        w = place(v, j)
        finger_pose = m["hands_mean"] + pca @ m["hands_components"][:PCA]
        d = torch.cdist(w, target)
        # Mostly keep MANO on the generated surface; covering every bit of a chunky mitten matters less, and is what made it curl.
        loss = 1.0 * d.min(dim=1).values.mean() + 1.0 * d.min(dim=0).values.mean() + 0.02 * (rot ** 2).sum() \
            + OPEN * (finger_pose ** 2).sum() + 0.01 * (betas ** 2).sum() + 2.0 * (trans ** 2).sum() \
            + 0.05 * (log_scale - log_scale.mean()).pow(2).sum()
        opt.zero_grad(); loss.backward(); opt.step()
    with torch.no_grad():
        v, j = forward(m, pca, betas, extra)
        w = place(v, j).numpy()
        placed_joints = place(j, j).numpy()
        # Put MANO's wrist end where the character's arm is narrowest: the real wrist, where a wristband sits. (The
        # predicted wrist joint and knuckles on a mitten-like hand sit too far out, which left a stretch of bare forearm
        # between the band and the new palm.) `offset`, a fraction of the hand's length, moves it further (+ toward
        # the fingers, - up the arm).
        k_mano = np.mean([(placed_joints[i] - wrist) @ fore_dir for i in (1, 4, 7, 10)])
        hand_len = float(((w - wrist) @ fore_dir).max())
        shift = float(np.clip(t_waist + offset * hand_len, -0.6 * k_mano, 0.3 * k_mano))
        w = (w + shift * fore_dir).astype(np.float32); placed_joints = placed_joints + shift * fore_dir
        thumb = placed_joints[15]                                  # MANO joint 15: the thumb's last joint
    thumb_error = float(np.linalg.norm(thumb - np.array(J[f"{side}HandThumb3"]["head"])))
    mesh = trimesh.Trimesh(w, m["faces"], process=False)
    # For rigging: MANO's joints and fingertips where the hand was placed, and its own skin weights per vertex.
    mesh.metadata["mano"] = dict(joints=placed_joints, tips=w[TIPS], vertices=w.copy(), weights=m["weights"].numpy(), fingers=np.array(fingers))
    if np.mean(np.einsum("ij,ij->i", mesh.face_normals, mesh.triangles_center - mesh.vertices.mean(axis=0))) < 0:
        mesh.invert()  # faces must point outward for the merge and the texture step
    report = dict(thumb_error=round(thumb_error, 4), wrist_scale=round(k_wrist, 3), length_scale=round(k_len, 3), chamfer=round(float(chamfer(torch.tensor(w), target)), 4), scale=[round(float(x), 3) for x in torch.exp(log_scale).detach()],
                  pose_norm=round(float((m["hands_mean"] + pca @ m["hands_components"][:PCA]).detach().norm()), 2), shift=round(shift, 4),
                  wrist_scale_xy=[round(float(x), 3) for x in k_wrist2], spread=spread, fingers=fingers, ring_at=round(float(ring_at), 4),
                  waist=round(t_waist, 4))
    return mesh, report
