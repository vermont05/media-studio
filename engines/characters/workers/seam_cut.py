#!/usr/bin/env python
"""Cut the skin where a forearm or hand was fused to the body.

    python seam_cut.py RIGGED.glb

A character drawn with a fist resting on its hip (or a forearm against its ribs) comes out of the 3D step as one surface
with the fist joined to the hip. Once the weights give the fist to the hand and the hip to the body, the triangles that
join them can only stretch: lifting the hand pulls a sheet of skin out of the hip (Goku's Angry). A forearm or hand is
never joined to the torso, hips or legs on a real body, so every triangle with one corner owned by a forearm/hand bone
and another owned by a body bone (not an arm, hand or shoulder) is dropped. Corners are owned by their strongest bone.
Joints inside the arm (elbow: forearm-upper arm, wrist: hand-forearm) and the shoulder (upper arm-chest) are untouched.
Only the index lists change, so every vertex keeps its index and its skin weights. Writes in place; plain numpy.
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from glb_textures import read_glb, write_glb   # noqa: E402

COMPONENT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
COUNT = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def accessor(doc, binary, index):
    acc = doc["accessors"][index]
    view = doc["bufferViews"][acc["bufferView"]]
    dtype = np.dtype(COMPONENT[acc["componentType"]])
    width = COUNT[acc["type"]]
    start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = view.get("byteStride", dtype.itemsize * width)
    raw = np.frombuffer(binary, np.uint8, count=stride * (acc["count"] - 1) + dtype.itemsize * width, offset=start)
    rows = np.lib.stride_tricks.as_strided(raw, (acc["count"], dtype.itemsize * width), (stride, 1))
    data = rows.copy().view(dtype).reshape(acc["count"], width)
    if acc.get("normalized") and dtype.kind in "ui":
        data = data.astype(np.float32) / np.iinfo(dtype).max
    return data


LOWER_ARM = ("forearm", "lowerarm", "hand", "thumb", "index", "middle", "ring", "pinky")   # Mixamo and Unreal names
UPPER_ARM = ("upperarm", "arm", "shoulder", "clavicle")


def group_of(name):
    lowered = name.lower()
    if any(k in lowered for k in LOWER_ARM):
        return 1   # forearm / hand / fingers
    if any(k in lowered for k in UPPER_ARM):
        return 2   # upper arm / shoulder: may join either side
    return 0       # body


def cut(path):
    doc, binary = read_glb(path)
    binary = bytearray(binary)
    dropped = kept = 0
    for node in doc.get("nodes", []):
        if "skin" not in node or "mesh" not in node:
            continue
        skin = doc["skins"][node["skin"]]
        groups = np.array([group_of(doc["nodes"][j].get("name", "")) for j in skin["joints"]])
        for prim in doc["meshes"][node["mesh"]]["primitives"]:
            attrs = prim["attributes"]
            if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs or "indices" not in prim:
                continue
            joints = accessor(doc, binary, attrs["JOINTS_0"]).astype(np.int64)
            weights = accessor(doc, binary, attrs["WEIGHTS_0"]).astype(np.float32)
            owner = groups[joints[np.arange(len(joints)), weights.argmax(1)]]
            acc = doc["accessors"][prim["indices"]]
            faces = accessor(doc, binary, prim["indices"]).reshape(-1, 3)
            g = owner[faces]
            bad = (g == 1).any(1) & (g == 0).any(1)
            if not bad.any():
                kept += len(faces)
                continue
            keep = faces[~bad].astype(COMPONENT[acc["componentType"]]).ravel()
            # the shorter list goes back into the same place; the accessor's count shrinks
            view = doc["bufferViews"][acc["bufferView"]]
            start = view.get("byteOffset", 0) + acc.get("byteOffset", 0)
            data = keep.tobytes()
            binary[start:start + len(data)] = data
            acc["count"] = int(len(keep))
            acc.pop("max", None); acc.pop("min", None)
            dropped += int(bad.sum()); kept += int((~bad).sum())
    if dropped:
        write_glb(path, doc, bytes(binary))
    return dropped, kept


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    dropped, kept = cut(sys.argv[1])
    print(f"seam_cut: {dropped} triangles joining a forearm or hand to the body dropped ({kept} kept)")
