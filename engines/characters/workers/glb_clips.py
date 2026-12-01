"""glb_clips.py — append Mixamo library clips as glTF animations to a rigged GLB.

Pure Python (json, struct, numpy). The server calls

    add_clips(rigged_glb_path, clips_dir, ids, output_path)

(reloading this module on each call). It keeps everything in the source GLB — mesh,
skin, and the existing animations — and appends one animation per clip id, named from
index.json. Each added animation has:

  * one time accessor (FLOAT SCALAR, with the min/max glTF requires on sampler inputs);
  * one rotation sampler per clip bone that exists as a node, targeting that node by
    name, written as FLOAT VEC4 quaternions kept to unit length; and
  * a translation sampler on the node "pelvis", computed the same way the web panel
    drives root motion:  restLocalPelvis + parentQuatInv * (hipsDeltaFraction * H),
    where H is the pelvis's world height above the mesh's lowest vertex.

New binary is appended to the GLB's BIN chunk. Every bufferView is 4-byte aligned and
VEC4 (quaternion) views are 16-byte aligned, as the spec calls for; the buffer length,
BIN chunk length and GLB header length are all updated. The result is written to a temp
file in the same directory and renamed over the target, so a caller never sees a partial
file. Quaternions stay float VEC4 and unit length throughout.
"""
import json
import struct
import os
import tempfile
from pathlib import Path

import numpy as np

_COMP_FLOAT = 5126
_JSON_CHUNK = 0x4E4F534A
_BIN_CHUNK = 0x004E4942


# ---- minimal 4x4 / quaternion helpers (numpy) ----
def _quat_to_mat4(q):
    x, y, z, w = q
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), 0],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), 0],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), 0],
        [0, 0, 0, 1],
    ], dtype=float)


def _node_mat4(node):
    t = node.get("translation", [0, 0, 0])
    r = node.get("rotation", [0, 0, 0, 1])
    s = node.get("scale", [1, 1, 1])
    S = np.diag([s[0], s[1], s[2], 1.0])
    R = _quat_to_mat4(r)
    T = np.eye(4)
    T[:3, 3] = t
    return T @ R @ S


def _mat_to_quat(R):
    m = R
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0:
        S = 2 * np.sqrt(tr + 1)
        x = (m[2, 1] - m[1, 2]) / S
        y = (m[0, 2] - m[2, 0]) / S
        z = (m[1, 0] - m[0, 1]) / S
        w = 0.25 * S
    elif (m[0, 0] > m[1, 1]) and (m[0, 0] > m[2, 2]):
        S = 2 * np.sqrt(1 + m[0, 0] - m[1, 1] - m[2, 2])
        x = 0.25 * S
        y = (m[0, 1] + m[1, 0]) / S
        z = (m[0, 2] + m[2, 0]) / S
        w = (m[2, 1] - m[1, 2]) / S
    elif m[1, 1] > m[2, 2]:
        S = 2 * np.sqrt(1 + m[1, 1] - m[0, 0] - m[2, 2])
        x = (m[0, 1] + m[1, 0]) / S
        y = 0.25 * S
        z = (m[1, 2] + m[2, 1]) / S
        w = (m[2, 0] - m[0, 2]) / S
    else:
        S = 2 * np.sqrt(1 + m[2, 2] - m[0, 0] - m[1, 1])
        x = (m[0, 2] + m[2, 0]) / S
        y = (m[1, 2] + m[2, 1]) / S
        z = 0.25 * S
        w = (m[1, 0] - m[0, 1]) / S
    q = np.array([x, y, z, w])
    n = np.linalg.norm(q)
    return q / n if n > 0 else np.array([0.0, 0.0, 0.0, 1.0])


def _qrot_vec(q, v):
    """Rotate 3-vector v by unit quaternion q (Hamilton), matching three.js applyQuaternion."""
    x, y, z, w = q
    qx = np.array([x, y, z], dtype=float)
    v = np.asarray(v, dtype=float)
    t = 2.0 * np.cross(qx, v)
    return v + w * t + np.cross(qx, t)


def _read_glb(path):
    with open(path, "rb") as f:
        data = f.read()
    magic, version, length = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF":
        raise ValueError("not a glTF binary file")
    off = 12
    json_bytes = None
    bin_bytes = None
    while off < length:
        clen, ctype = struct.unpack_from("<II", data, off)
        off += 8
        if ctype == _JSON_CHUNK:
            json_bytes = data[off:off + clen]
        elif ctype == _BIN_CHUNK:
            bin_bytes = data[off:off + clen]
        off += clen
    if json_bytes is None:
        raise ValueError("GLB has no JSON chunk")
    if bin_bytes is None:
        bin_bytes = b""
    return json.loads(json_bytes), bin_bytes


def _write_glb(path, gltf, bin_bytes):
    js = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    bn = bytes(bin_bytes)
    bn += b"\x00" * ((4 - len(bn) % 4) % 4)
    total = 12 + (8 + len(js)) + (8 + len(bn))
    out = Path(path)
    fd, tmp = tempfile.mkstemp(dir=str(out.parent), suffix=".glb.tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(struct.pack("<4sII", b"glTF", 2, total))
            f.write(struct.pack("<II", len(js), _JSON_CHUNK))
            f.write(js)
            f.write(struct.pack("<II", len(bn), _BIN_CHUNK))
            f.write(bn)
        os.replace(tmp, out)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _world_matrices(gltf):
    """World matrix for every node, from the scene root down. Returns {nodeIndex: mat4}."""
    nodes = gltf["nodes"]
    children = {i: n.get("children", []) for i, n in enumerate(nodes)}
    scene = gltf["scenes"][gltf.get("scene", 0)]
    world = {}

    def visit(i, parent):
        M = parent @ _node_mat4(nodes[i])
        world[i] = M
        for c in children.get(i, []):
            visit(c, M)

    for r in scene.get("nodes", []):
        visit(r, np.eye(4))
    return world


def _pelvis_info(gltf, bin_bytes):
    """restLocal pelvis translation, parent world-quaternion inverse, and H (pelvis height
    above the mesh's lowest vertex), computed the same way the web panel derives them."""
    nodes = gltf["nodes"]
    pelvis = next((i for i, n in enumerate(nodes) if n.get("name") == "pelvis"), None)
    if pelvis is None:
        return None
    world = _world_matrices(gltf)
    pelvis_world_y = float(world[pelvis][1, 3])
    # lowest vertex of the skinned mesh, in world space
    lowest_y = None
    mesh_node = next((i for i, n in enumerate(nodes) if "mesh" in n), None)
    if mesh_node is not None:
        mesh = gltf["meshes"][nodes[mesh_node]["mesh"]]
        pos_acc_idx = mesh["primitives"][0]["attributes"].get("POSITION")
        if pos_acc_idx is not None:
            acc = gltf["accessors"][pos_acc_idx]
            bv = gltf["bufferViews"][acc["bufferView"]]
            n = acc["count"]
            off = bv.get("byteOffset", 0)
            verts = np.frombuffer(bin_bytes, dtype=np.float32, count=n * 3, offset=off).reshape(n, 3)
            wv = (np.hstack([verts, np.ones((n, 1))]) @ world[mesh_node].T)[:, :3]
            lowest_y = float(wv[:, 1].min())
    if lowest_y is None:
        # no mesh: fall back to the lowest joint, so H is still a sensible hip height
        joint_ys = [float(world[i][1, 3]) for i in world]
        lowest_y = min(joint_ys) if joint_ys else pelvis_world_y
    H = max(0.05, pelvis_world_y - lowest_y)
    rest_local = list(nodes[pelvis].get("translation", [0.0, 0.0, 0.0]))
    parent_idx = None
    for i, n in enumerate(nodes):
        if pelvis in n.get("children", []):
            parent_idx = i
            break
    if parent_idx is not None and parent_idx in world:
        parent_quat = _mat_to_quat(world[parent_idx][:3, :3])
    else:
        parent_quat = np.array([0.0, 0.0, 0.0, 1.0])
    # unit-quaternion inverse == conjugate (negate the vector part)
    parent_quat_inv = np.array([parent_quat[0], parent_quat[1], parent_quat[2], -parent_quat[3]])
    return {"restLocal": np.array(rest_local, dtype=float), "parentQuatInv": parent_quat_inv, "H": H}


def _pelvis_translation(clip, pelvis):
    """Per-frame pelvis local translation, matching the panel: restLocal + pQInv*(delta*H)."""
    rest = pelvis["restLocal"]
    pqi = pelvis["parentQuatInv"]
    H = pelvis["H"]
    hips = np.asarray(clip["hips"], dtype=np.float64).reshape(-1, 3)
    d_world = hips * H
    d_local = np.array([_qrot_vec(pqi, row) for row in d_world])
    return (rest[None, :] + d_local).astype(np.float32)


def add_clips(rigged_glb_path, clips_dir, ids, output_path):
    gltf, bin_bytes = _read_glb(rigged_glb_path)
    clips_dir = Path(clips_dir)
    pelvis = _pelvis_info(gltf, bin_bytes)
    name_to_node = {n["name"]: i for i, n in enumerate(gltf["nodes"]) if "name" in n}

    # names straight from index.json (fall back to the clip's own name, then the id)
    try:
        index = {e["id"]: e.get("name") for e in json.loads((clips_dir / "index.json").read_text())}
    except (OSError, ValueError):
        index = {}

    buf_len = gltf["buffers"][0]["byteLength"]
    region = bytearray()
    cursor = buf_len  # absolute buffer offset, so alignment is correct even if buf_len isn't 16-aligned

    def alloc(data, align):
        nonlocal cursor
        pad = (align - cursor % align) % align
        region.extend(b"\x00" * pad)
        off = cursor + pad
        region.extend(data)
        cursor = off + len(data)
        return off

    buffer_views = list(gltf.get("bufferViews", []))
    accessors = list(gltf.get("accessors", []))
    animations = list(gltf.get("animations", []))

    def add_buffer_view(data, align):
        off = alloc(data, align)
        buffer_views.append({"buffer": 0, "byteOffset": off, "byteLength": len(data)})
        return len(buffer_views) - 1

    def add_accessor(bv, count, vtype, minmax=None):
        a = {"bufferView": bv, "componentType": _COMP_FLOAT, "count": count, "type": vtype}
        if minmax is not None:
            a["min"] = minmax[0]
            a["max"] = minmax[1]
        accessors.append(a)
        return len(accessors) - 1

    added = 0
    for cid in ids:
        try:
            clip = json.loads((clips_dir / f"{cid}.json").read_text())
        except (OSError, ValueError):
            continue
        n_frames = len(clip.get("hips", [])) // 3
        if n_frames < 1:
            continue
        fps = float(clip.get("fps", 30) or 30)
        times = (np.arange(n_frames, dtype=np.float64) / fps).astype(np.float32)
        time_bv = add_buffer_view(times.astype("<f4").tobytes(), 4)
        time_acc = add_accessor(time_bv, n_frames, "SCALAR",
                                minmax=([float(times[0])], [float(times[-1])]))

        samplers, channels = [], []
        # one rotation channel per clip bone that this character actually has as a node
        for bone_name, vals in (clip.get("bones") or {}).items():
            node = name_to_node.get(bone_name)
            if node is None:
                continue
            q = np.asarray(vals, dtype=np.float32).reshape(-1, 4)
            if len(q) != n_frames:
                continue
            nrm = np.linalg.norm(q, axis=1, keepdims=True)
            nrm[nrm == 0] = 1.0
            q = (q / nrm).astype("<f4")
            q_bv = add_buffer_view(q.tobytes(), 16)
            q_acc = add_accessor(q_bv, n_frames, "VEC4")
            samplers.append({"input": time_acc, "output": q_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": len(samplers) - 1,
                             "target": {"node": node, "path": "rotation"}})
        # pelvis root motion, same formula the panel uses
        if pelvis is not None and "pelvis" in name_to_node:
            pos = _pelvis_translation(clip, pelvis)
            p_bv = add_buffer_view(pos.tobytes(), 4)
            p_acc = add_accessor(p_bv, n_frames, "VEC3")
            samplers.append({"input": time_acc, "output": p_acc, "interpolation": "LINEAR"})
            channels.append({"sampler": len(samplers) - 1,
                             "target": {"node": name_to_node["pelvis"], "path": "translation"}})

        if not samplers:
            # nothing this character can play; drop the time bufferView/accessor we added
            del buffer_views[time_bv]
            del accessors[time_acc]
            continue
        animations.append({"name": index.get(cid) or clip.get("name") or cid,
                           "samplers": samplers, "channels": channels})
        added += 1

    region.extend(b"\x00" * ((4 - len(region) % 4) % 4))
    gltf["bufferViews"] = buffer_views
    gltf["accessors"] = accessors
    gltf["animations"] = animations
    gltf["buffers"][0]["byteLength"] = buf_len + len(region)
    _write_glb(output_path, gltf, bin_bytes + bytes(region))
    return added
