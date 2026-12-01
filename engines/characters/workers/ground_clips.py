#!/usr/bin/env python
"""Put a rigged GLB's feet on the floor in every animation, and keep hands and head from going through it, in place.

  ground_clips.py RIGGED.glb

The clips are retargeted from a reference human: they set every bone to the reference's pose, so a character whose legs
stand bent or wide at rest (a Mewtwo drawn in its stance) gets straightened legs that reach below the floor, or shorter
ones that hover. For each animation this computes the feet's lowest point over the whole clip (forward kinematics on
the foot and toe bones) and shifts the pelvis's position track so that point sits where the feet sit at rest. Only the
pelvis translation values change (same size, written back into the binary chunk); nothing else in the file moves.
Run with any python that has numpy.
"""
import json, struct, sys
from pathlib import Path

import numpy as np

FEET = ("foot_l", "foot_r", "ball_l", "ball_r", "ball_leaf_l", "ball_leaf_r")
# anything else that may touch the floor: a handstand, a crawl, a cartwheel, a headstand
CONTACTS = FEET + ("hand_l", "hand_r", "middle_04_leaf_l", "middle_04_leaf_r", "index_04_leaf_l", "index_04_leaf_r", "head_leaf")
EASE_SECONDS = 0.15   # a per-frame lift is held and eased over this much time each side, so it never pops
PELVIS = "pelvis"
TOLERANCE = 0.002   # metres-ish (model units): don't rewrite a file for less


def quat_matrix(q):
    x, y, z, w = q / max(np.linalg.norm(q), 1e-12)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])


def main():
    path = Path(sys.argv[1])
    data = bytearray(path.read_bytes())
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + length])
    bin_start = 20 + length + 8
    nodes = doc["nodes"]
    names = {node.get("name"): i for i, node in enumerate(nodes)}
    if PELVIS not in names or not any(foot in names for foot in FEET) or not doc.get("animations"):
        print(json.dumps({"grounded": 0, "reason": "no pelvis, feet or animations"}))
        return
    parent = {}
    for i, node in enumerate(nodes):
        for child in node.get("children", []):
            parent[child] = i

    def accessor(index):
        acc = doc["accessors"][index]
        view = doc["bufferViews"][acc["bufferView"]]
        width = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[acc["type"]]
        assert acc["componentType"] == 5126, "float accessors only"
        assert view.get("byteStride") in (None, 4 * width), "tightly packed accessors only"
        offset = bin_start + view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        return offset, np.frombuffer(bytes(data[offset:offset + 4 * width * acc["count"]]), np.float32).reshape(-1, width).copy()

    def rest(i):
        node = nodes[i]
        return (np.array(node.get("translation", [0, 0, 0]), float), np.array(node.get("rotation", [0, 0, 0, 1]), float),
                np.array(node.get("scale", [1, 1, 1]), float))

    chain = set()
    for foot in CONTACTS:
        i = names.get(foot)
        while i is not None:
            chain.add(i)
            i = parent.get(i)

    def world(local):
        """World position of each node in `chain` given {node: (t, q, s)} (missing nodes at rest)."""
        cache = {}

        def matrix(i):
            if i in cache:
                return cache[i]
            t, q, s = local.get(i) or rest(i)
            m = np.eye(4); m[:3, :3] = quat_matrix(q) * s; m[:3, 3] = t
            if i in parent:
                m = matrix(parent[i]) @ m
            cache[i] = m
            return m
        return {i: matrix(i) for i in chain}

    rest_world = world({})
    up = 1   # glTF: +Y up
    rest_low = min(rest_world[names[f]][up, 3] for f in FEET if f in names)
    pelvis = names[PELVIS]
    report = {}
    for animation in doc["animations"]:
        tracks, pelvis_track = {}, None
        for channel in animation["channels"]:
            target = channel["target"]
            if target.get("node") not in chain or target["path"] not in ("translation", "rotation", "scale"):
                continue
            sampler = animation["samplers"][channel["sampler"]]
            _, times = accessor(sampler["input"])
            offset, values = accessor(sampler["output"])
            tracks[(target["node"], target["path"])] = (times.ravel(), values)
            if target["node"] == pelvis and target["path"] == "translation":
                pelvis_track = (offset, values, sampler["output"])
        if not tracks or pelvis_track is None:
            continue
        times = np.unique(np.concatenate([t for t, _ in tracks.values()]))

        def sample(key, time):
            t, v = tracks[key]
            if time <= t[0]:
                return v[0]
            if time >= t[-1]:
                return v[-1]
            k = np.searchsorted(t, time) - 1
            a = (time - t[k]) / max(t[k + 1] - t[k], 1e-9)
            value = v[k] * (1 - a) + v[k + 1] * a
            return value
        lowest = np.inf
        p_offset, p_values, _ = pelvis_track
        p_times = tracks[(pelvis, "translation")][0]
        any_low = []
        for time in times:
            local = {}
            for i in chain:
                t, q, s = rest(i)
                if (i, "translation") in tracks: t = sample((i, "translation"), time)
                if (i, "rotation") in tracks:
                    q0 = tracks[(i, "rotation")][1]
                    q = sample((i, "rotation"), time)
                if (i, "scale") in tracks: s = sample((i, "scale"), time)
                local[i] = (np.asarray(t, float), np.asarray(q, float), np.asarray(s, float))
            positions = world(local)
            feet = min(positions[names[f]][up, 3] for f in FEET if f in names)
            lowest = min(lowest, feet)
            any_low.append(min(feet, min(positions[names[f]][up, 3] for f in CONTACTS if f in names)))
        lift = rest_low - lowest
        # frame by frame: whatever still reaches below the feet's rest level after the clip-wide lift (hands in a
        # handstand) lifts the body just enough, held and eased over EASE_SECONDS so it never pops
        need = np.interp(p_times, times, np.maximum(0.0, rest_low - (np.array(any_low) + lift)))
        step = float(np.median(np.diff(p_times))) if len(p_times) > 1 else 1.0
        reach = max(1, int(round(EASE_SECONDS / max(step, 1e-6))))
        held = np.array([need[max(0, i - reach):i + reach + 1].max() for i in range(len(need))])
        eased = np.array([held[max(0, i - reach):i + reach + 1].mean() for i in range(len(held))])
        extra = np.maximum(eased, need)
        if abs(lift) < TOLERANCE and extra.max() < TOLERANCE:
            continue
        # the lift is along world up; the pelvis track lives in its parent's space
        parent_matrix = rest_world[parent[pelvis]] if pelvis in parent else np.eye(4)
        linear = parent_matrix[:3, :3]
        offset, values, _ = pelvis_track
        rise = np.zeros((len(values), 3)); rise[:, 1] = lift + extra[:len(values)]
        values = values + np.linalg.solve(linear, rise.T).T.astype(np.float32)
        data[offset:offset + values.nbytes] = values.astype(np.float32).tobytes()
        acc = doc["accessors"][pelvis_track[2]]
        if "min" in acc and "max" in acc:
            acc["min"] = values.min(0).tolist(); acc["max"] = values.max(0).tolist()
        report[animation.get("name", "?")] = round(float(lift), 4) if extra.max() < TOLERANCE else {"lift": round(float(lift), 4), "contacts": round(float(extra.max()), 4)}
    if report:
        chunk = json.dumps(doc, separators=(",", ":")).encode()
        chunk += b" " * (-len(chunk) % 4)
        rest_bytes = bytes(data[20 + length:])
        out = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(chunk) + len(rest_bytes)) + struct.pack("<II", len(chunk), 0x4E4F534A) + chunk + rest_bytes
        temp = path.with_suffix(".grounding.glb")
        temp.write_bytes(out)
        temp.replace(path)
    print(json.dumps({"grounded": len(report), "lift": report}))


if __name__ == "__main__":
    main()
