#!/usr/bin/env python
"""Predict a humanoid skeleton's joints and skin weights for a GLB with Make-It-Animatable, without Blender.

Run with ~/src/mia-env/bin/python. Writes JSON: {"bbox": [min, max], "bones": [names], "vertices": n, "joints": {name: {"head": xyz, "tail": xyz}}}
in the GLB's own coordinates, and beside it OUTPUT with .weights.bin in place of .json: for each vertex in file order, four bone
indices then four weights out of 255, all bytes. Names are the 52 Mixamo-layout bones, which the rig page maps onto Mesh2Motion's skeleton.

Only the joint and weight models are loaded. The project's Blender module is replaced by a stand-in that supplies the bone
hierarchy, which is all the prediction code reads from it.
"""
import argparse
import json
import os
import sys
import types
from pathlib import Path

SRC = Path(os.environ.get("TURNAROUND_MIA_DIR", Path.home() / "src/Make-It-Animatable"))
PYTORCH3D = Path(os.environ.get("TURNAROUND_PYTORCH3D_DIR", Path.home() / "src/pytorch3d"))
PREFIX = "mixamorig:"
N = 32768
HANDS_RATIO = 0.5
INFLUENCES = 4  # per vertex, the most a GLB skin holds
CHUNK = 100000  # vertices per weight batch
FINGERS = ("Thumb", "Index", "Middle", "Ring", "Pinky")


def children_of():
    """The Mixamo bone hierarchy."""
    tree = {"Hips": ["Spine", "LeftUpLeg", "RightUpLeg"], "Spine": ["Spine1"], "Spine1": ["Spine2"], "Spine2": ["Neck", "LeftShoulder", "RightShoulder"], "Neck": ["Head"]}
    for side in ("Left", "Right"):
        tree[f"{side}Shoulder"] = [f"{side}Arm"]
        tree[f"{side}Arm"] = [f"{side}ForeArm"]
        tree[f"{side}ForeArm"] = [f"{side}Hand"]
        tree[f"{side}Hand"] = [f"{side}Hand{finger}1" for finger in FINGERS]
        for finger in FINGERS:
            tree[f"{side}Hand{finger}1"] = [f"{side}Hand{finger}2"]
            tree[f"{side}Hand{finger}2"] = [f"{side}Hand{finger}3"]
        tree[f"{side}UpLeg"] = [f"{side}Leg"]
        tree[f"{side}Leg"] = [f"{side}Foot"]
        tree[f"{side}Foot"] = [f"{side}ToeBase"]
    return tree


class FakeBone:
    def __init__(self, name, tree):
        self.name = PREFIX + name
        self.children = [FakeBone(child, tree) for child in tree.get(name, [])]


class FakeBones(dict):
    def __missing__(self, key):
        raise KeyError(key)


def install_blender_stand_in():
    armature = types.SimpleNamespace(data=types.SimpleNamespace(bones=FakeBones({f"{PREFIX}Hips": FakeBone("Hips", children_of())})))
    stand_in = types.ModuleType("util.blender_utils")
    stand_in.bpy = types.ModuleType("bpy")
    stand_in.Object = object
    stand_in.reset = lambda: None
    stand_in.load_file = lambda path: []
    stand_in.get_armature_obj = lambda objects: armature
    sys.modules["util.blender_utils"] = stand_in
    original_isfile = os.path.isfile
    os.path.isfile = lambda path: str(path).endswith("Mixamo/bones.fbx") or original_isfile(path)  # the hierarchy above replaces this file


def clean_weights(weights, bones, vertices, head_tail):
    """Remove the prediction's two known slips: everything above the top of the head follows the head, and no vertex mixes left and right limbs."""
    import torch

    names = list(bones)
    left = torch.tensor(["Left" in name for name in names])
    right = torch.tensor(["Right" in name for name in names])
    dominant = weights.argmax(dim=-1)
    weights = weights.clone()
    weights[left[dominant]] = weights[left[dominant]] * (~right).float()
    weights[right[dominant]] = weights[right[dominant]] * (~left).float()
    above_head = vertices[:, 1] >= head_tail[1]
    weights[above_head] = 0
    weights[above_head, bones[PREFIX + "Head"]] = 1
    return weights


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("glb", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    glb, output = args.glb.resolve(), args.output.resolve()

    sys.path[:0] = [str(SRC), str(PYTORCH3D)]
    os.chdir(SRC)
    install_blender_stand_in()

    import numpy as np
    import torch
    import trimesh
    from pytorch3d.transforms import Transform3d

    from model import PCAE
    from util.dataset_mixamo import BONES_IDX_DICT, JOINTS_NUM, KINEMATIC_TREE, get_hips_transform
    from util.utils import fix_random, get_normalize_transform, sample_mesh

    fix_random()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    coarse = PCAE(N=N, input_normal=False, deterministic=True, output_dim=JOINTS_NUM, predict_bw=False, predict_joints=True, predict_joints_tail=True)
    coarse.load("output/best/new/joints_coarse.pth")
    coarse.to(device).eval()
    fine = PCAE(N=N, input_normal=False, deterministic=True, hierarchical_ratio=HANDS_RATIO, output_dim=JOINTS_NUM, kinematic_tree=KINEMATIC_TREE,
                predict_bw=False, predict_joints=True, predict_joints_tail=True, joints_attn_causal=True)
    fine.load("output/best/new/joints.pth")
    fine.to(device).eval()
    skinning = PCAE(N=N, input_normal=False, deterministic=True, hierarchical_ratio=HANDS_RATIO, output_dim=JOINTS_NUM)
    skinning.load("output/best/new/bw.pth")
    skinning.to(device).eval()

    mesh = trimesh.load(glb, force="mesh", process=False)  # unprocessed, so vertices stay in file order for the weights
    index = lambda name: BONES_IDX_DICT[PREFIX + name]
    points = torch.from_numpy(sample_mesh(mesh, N).astype(np.float32)).unsqueeze(0)

    with torch.no_grad():
        # Coarse pass: find the hips, turn the body to face +z, and locate the hands so the fine pass can sample them densely.
        norm = get_normalize_transform(points, keep_ratio=True, recenter=True)
        normed = norm.transform_points(points)
        joints = coarse(normed.to(device)).joints.cpu()
        heads, tails = joints[..., :3], joints[..., 3:]
        rotate = Transform3d(matrix=get_hips_transform(heads[:, index("Hips")], heads[:, index("RightUpLeg")], heads[:, index("LeftUpLeg")]).transpose(-1, -2))
        to_hips = norm.compose(rotate)
        tails_hips = rotate.transform_points(tails).squeeze(0).numpy()
        hands = [tails_hips[index("LeftHand")], tails_hips[index("RightHand")]]

        aligned = mesh.copy()
        aligned.vertices = to_hips.transform_points(torch.from_numpy(np.array(mesh.vertices, dtype=np.float32)).unsqueeze(0)).squeeze(0).numpy()
        points = torch.from_numpy(sample_mesh(aligned, N, attn_ratio=HANDS_RATIO, attn_centers=hands).astype(np.float32)).unsqueeze(0)

        # Fine pass.
        scale = get_normalize_transform(points, keep_ratio=True, recenter=False)
        normed_points = scale.transform_points(points).to(device)
        joints = fine(normed_points).joints.cpu()
        back = to_hips.compose(scale).inverse()
        heads, tails = back.transform_points(joints[..., :3]).squeeze(0).numpy(), back.transform_points(joints[..., 3:]).squeeze(0).numpy()

        vertices = scale.transform_points(torch.from_numpy(aligned.vertices.astype(np.float32)).unsqueeze(0)).to(device)
        weights = torch.cat([skinning(normed_points, part).bw.cpu() for part in torch.split(vertices, CHUNK, dim=-2)], dim=-2).squeeze(0)
        weights = clean_weights(weights, BONES_IDX_DICT, vertices.squeeze(0).cpu(), joints.squeeze(0)[index("Head"), 3:])

    names = [name[len(PREFIX):] for name in BONES_IDX_DICT]
    joints_out = {name[len(PREFIX):]: {"head": heads[i].tolist(), "tail": tails[i].tolist()} for name, i in BONES_IDX_DICT.items()}
    hands_npz = glb.parent / "hands.npz"
    if hands_npz.exists():
        # The hands were replaced by a hand model: rig them from it (hand_rig.py) instead of from the prediction.
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import hand_rig
        dense, hand_report = hand_rig.apply(hands_npz, joints_out, names, np.asarray(mesh.vertices), np.asarray(mesh.faces), weights.numpy())
        weights = torch.from_numpy(dense.astype(np.float32))
        print("hands from", hands_npz.name, json.dumps(hand_report), flush=True)

    # Blend across the crotch, so the legs can spread without tearing the surface between them (crotch_blend.py).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import crotch_blend
    dense, crotch_report = crotch_blend.blend(np.asarray(mesh.vertices), np.asarray(mesh.faces), weights.numpy().astype(np.float64), names, joints_out)
    weights = torch.from_numpy(dense.astype(np.float32))
    print("crotch", json.dumps(crotch_report), flush=True)

    # Tails and other appendages: give the geometry the humanoid skeleton doesn't explain rigid Hips weight, so the
    # legs stop dragging it (appendage_blend.py).
    import appendage_blend
    dense, appendage_report = appendage_blend.blend(np.asarray(mesh.vertices), np.asarray(mesh.faces), weights.numpy().astype(np.float64), names, joints_out)
    weights = torch.from_numpy(dense.astype(np.float32))
    print("appendages", json.dumps(appendage_report), flush=True)

    top, bones = torch.topk(weights, INFLUENCES, dim=-1)
    top = top / top.sum(dim=-1, keepdim=True).clamp_min(1e-8)
    data = np.concatenate([bones.numpy().astype(np.uint8), np.rint(top.numpy() * 255).astype(np.uint8)], axis=1)
    output.with_suffix(".weights.bin").write_bytes(data.tobytes())

    result = {"bbox": [mesh.bounds[0].tolist(), mesh.bounds[1].tolist()], "bones": names, "vertices": len(mesh.vertices), "joints": joints_out}
    output.write_text(json.dumps(result))
    span = mesh.bounds[1] - mesh.bounds[0]
    print(f"{len(result['joints'])} joints; mesh {span.round(3).tolist()}; device {device}", flush=True)


if __name__ == "__main__":
    main()
