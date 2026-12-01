#!/usr/bin/env python
"""Give a rigged GLB back the textures of the model it was rigged from.

    python glb_textures.py SOURCE.glb RIGGED.glb

The rig page (Mesh2Motion in headless Chrome) sometimes fails to load a big texture ("GLTFLoader: Couldn't load
texture blob:…") and then exports the rig with a plain white material. The rig keeps every vertex's UVs, so the source's
pictures, textures, samplers and materials can be put back as they were. Only runs when the rigged file has fewer
pictures than the source and the same number of materials; otherwise it leaves the file alone and says why.
Writes in place (through a temp file). Plain stdlib, so any python can run it.
"""
import json
import struct
import sys
from pathlib import Path

GLB_MAGIC, JSON_CHUNK, BIN_CHUNK = 0x46546C67, 0x4E4F534A, 0x004E4942


def read_glb(path):
    data = Path(path).read_bytes()
    magic, _, _ = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise ValueError(f"{path} is not a GLB file")
    offset, doc, binary = 12, None, b""
    while offset < len(data):
        length, kind = struct.unpack_from("<II", data, offset)
        chunk = data[offset + 8:offset + 8 + length]
        if kind == JSON_CHUNK:
            doc = json.loads(chunk)
        elif kind == BIN_CHUNK:
            binary = bytes(chunk)
        offset += 8 + length
    return doc, binary


def write_glb(path, doc, binary):
    text = json.dumps(doc, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    binary += b"\0" * (-len(binary) % 4)
    total = 12 + 8 + len(text) + (8 + len(binary) if binary else 0)
    out = struct.pack("<III", GLB_MAGIC, 2, total) + struct.pack("<II", len(text), JSON_CHUNK) + text
    if binary:
        out += struct.pack("<II", len(binary), BIN_CHUNK) + binary
    temp = Path(path).with_suffix(".textures.tmp")
    temp.write_bytes(out)
    temp.replace(path)


def view_bytes(doc, binary, index):
    view = doc["bufferViews"][index]
    start = view.get("byteOffset", 0)
    return binary[start:start + view["byteLength"]]


def graft(source_path, target_path):
    source, source_bin = read_glb(source_path)
    target, target_bin = read_glb(target_path)
    have, want = len(target.get("images", [])), len(source.get("images", []))
    if want == 0 or have >= want:
        return f"textures kept ({have} of {want} pictures)"
    if len(source.get("materials", [])) != len(target.get("materials", [])):
        return (f"left alone: {len(source.get('materials', []))} materials in the source, "
                f"{len(target.get('materials', []))} in the rig")
    binary = bytearray(target_bin)
    views = target.setdefault("bufferViews", [])
    images = []
    for image in source["images"]:
        if "bufferView" not in image:   # an external or data-URI picture: carried over as it was
            images.append(dict(image))
            continue
        data = view_bytes(source, source_bin, image["bufferView"])
        binary += b"\0" * (-len(binary) % 4)
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data)})
        binary += data
        images.append({key: value for key, value in image.items() if key != "bufferView"} | {"bufferView": len(views) - 1})
    # the rig's own (partial) pictures are dropped from the index lists; their bytes stay as dead weight in BIN
    target["images"] = images
    target["textures"] = [dict(texture) for texture in source.get("textures", [])]
    if source.get("samplers"):
        target["samplers"] = [dict(sampler) for sampler in source["samplers"]]
    else:
        target.pop("samplers", None)
    target["materials"] = [json.loads(json.dumps(material)) for material in source["materials"]]
    target.setdefault("buffers", [{}])[0]["byteLength"] = len(binary) + (-len(binary) % 4)
    write_glb(target_path, target, bytes(binary))
    return f"textures restored ({have} -> {want} pictures)"


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(f"glb_textures: {graft(sys.argv[1], sys.argv[2])}")
