#!/usr/bin/env python
"""Blender's automatic ("bone heat") skin weights for a skeleton on a closed surface. Run with Blender's Python module
(~/rig-blender/.venv/bin/python, bpy 4.5):

  bone_heat.py SURFACE.npz JOINTS.json OUT.npz [--faces 60000]

SURFACE.npz holds "vertices" and "faces" of the closed body (any frame; JOINTS.json's head/tail positions are in the same
frame). The surface is decimated to about --faces triangles in Blender (heat weighting is slow and fragile on very dense
meshes), the 52-bone armature is built from the joints with the Mixamo hierarchy, the mesh is parented with automatic
weights, and OUT.npz gets "vertices" (the decimated surface) and "weights" (vertices x bones, in JOINTS.json's bone order,
rows summing to 1; rows with no weight are left 0 for the caller to fill).
"""
import argparse, json, sys

import bpy
import numpy as np

PARENT = {"Spine": "Hips", "Spine1": "Spine", "Spine2": "Spine1", "Neck": "Spine2", "Head": "Neck",
          "LeftUpLeg": "Hips", "RightUpLeg": "Hips"}
for side in ("Left", "Right"):
    PARENT.update({f"{side}Shoulder": "Spine2", f"{side}Arm": f"{side}Shoulder", f"{side}ForeArm": f"{side}Arm",
                   f"{side}Hand": f"{side}ForeArm", f"{side}Leg": f"{side}UpLeg", f"{side}Foot": f"{side}Leg",
                   f"{side}ToeBase": f"{side}Foot"})
    for finger in ("Thumb", "Index", "Middle", "Ring", "Pinky"):
        PARENT[f"{side}Hand{finger}1"] = f"{side}Hand"
        PARENT[f"{side}Hand{finger}2"] = f"{side}Hand{finger}1"
        PARENT[f"{side}Hand{finger}3"] = f"{side}Hand{finger}2"


def main():
    argv = sys.argv[1:]
    ap = argparse.ArgumentParser()
    ap.add_argument("surface"); ap.add_argument("joints"); ap.add_argument("out")
    ap.add_argument("--faces", type=int, default=60000)
    a = ap.parse_args(argv)
    data = np.load(a.surface)
    V, F = data["vertices"].astype(np.float64), data["faces"].astype(np.int64)
    rig = json.loads(open(a.joints).read())
    names, joints = rig["bones"], rig["joints"]

    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = bpy.data.meshes.new("body")
    mesh.from_pydata(V.tolist(), [], F.tolist())
    mesh.update()
    body = bpy.data.objects.new("body", mesh)
    bpy.context.scene.collection.objects.link(body)
    if len(F) > a.faces:
        decimate = body.modifiers.new("decimate", "DECIMATE")
        decimate.ratio = a.faces / len(F)
        bpy.context.view_layer.objects.active = body
        bpy.ops.object.modifier_apply(modifier=decimate.name)

    armature = bpy.data.armatures.new("rig")
    skeleton = bpy.data.objects.new("rig", armature)
    bpy.context.scene.collection.objects.link(skeleton)
    bpy.context.view_layer.objects.active = skeleton
    bpy.ops.object.mode_set(mode="EDIT")
    edit = {}
    for name in names:
        bone = armature.edit_bones.new(name)
        bone.head = joints[name]["head"]
        bone.tail = joints[name]["tail"]
        if (bone.tail - bone.head).length < 1e-4:
            bone.tail = bone.head + type(bone.head)((0, 0.01, 0))
        edit[name] = bone
    for name, parent in PARENT.items():
        if name in edit and parent in edit:
            edit[name].parent = edit[parent]
    bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.object.select_all(action="DESELECT")
    body.select_set(True)
    skeleton.select_set(True)
    bpy.context.view_layer.objects.active = skeleton
    bpy.ops.object.parent_set(type="ARMATURE_AUTO")

    mesh = body.data
    n = len(mesh.vertices)
    W = np.zeros((n, len(names)), np.float32)
    column = {group.index: names.index(group.name) for group in body.vertex_groups if group.name in names}
    for vertex in mesh.vertices:
        for g in vertex.groups:
            if g.group in column:
                W[vertex.index, column[g.group]] = g.weight
    total = W.sum(1, keepdims=True)
    empty = int((total[:, 0] == 0).sum())
    W = np.where(total > 0, W / np.maximum(total, 1e-12), 0)
    out_v = np.array([v.co[:] for v in mesh.vertices], np.float32)
    out_f = np.array([p.vertices[:] for p in mesh.polygons if len(p.vertices) == 3], np.int64)
    np.savez(a.out, vertices=out_v, faces=out_f, weights=W)
    print(json.dumps({"surface_vertices": n, "unweighted": empty}), flush=True)


if __name__ == "__main__":
    main()
