#!/usr/bin/env python
"""Give replaced hands the same triangle size as the rest of the body. Usage: hand_density.py MESH.glb HANDS.npz JOINTS.json OUT.glb

After the whole mesh is simplified to a face budget, the simplifier keeps many more, smaller triangles on the hands than on
the body (fingers are curvier than a belly), so they look more detailed than everything around them. This remeshes only
the hands, isotropically, at the body's mean edge length. Run with the Hunyuan3D venv (pymeshlab).
"""
import argparse, json

import numpy as np
import pymeshlab
import trimesh
from scipy.spatial import cKDTree


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesh"); parser.add_argument("hands"); parser.add_argument("joints"); parser.add_argument("output")
    parser.add_argument("--margin", type=float, default=0.03, help="how far past the MANO hand's surface (metres) counts as hand: covers thickened fingers")
    parser.add_argument("--scale", type=float, default=1.0, help="hand edge length against the body's (above 1: coarser hands)")
    parser.add_argument("--max-faces", type=int, default=0, help="first simplify the whole mesh to this many faces (0 keeps all)")
    parser.add_argument("--report", help="also write the report (the JSON printed at the end) to this file")
    args = parser.parse_args()

    mesh = trimesh.load(args.mesh, force="mesh", process=False)
    if args.max_faces and len(mesh.faces) > args.max_faces:
        from hy3dgen.shapegen import FaceReducer
        mesh = FaceReducer()(mesh, max_facenum=args.max_faces)
    d = np.load(args.hands)
    J = json.load(open(args.joints))["joints"]
    V = np.asarray(mesh.vertices)
    hand = np.zeros(len(V), bool)
    for side in ("Left", "Right"):
        wrist = np.array(J[f"{side}Hand"]["head"])
        axis = wrist - np.array(J[f"{side}ForeArm"]["head"]); axis /= np.linalg.norm(axis)
        start = (d[f"{side}_joints"][0] - wrist) @ axis
        near = cKDTree(d[f"{side}_vertices"]).query(V, distance_upper_bound=args.margin)[0] < args.margin
        hand |= near & ((V - wrist) @ axis > start)
    e = mesh.edges_unique
    body_edges = ~hand[e[:, 0]] & ~hand[e[:, 1]]
    hand_edges = hand[e[:, 0]] & hand[e[:, 1]]
    target = float(mesh.edges_unique_length[body_edges].mean()) * args.scale
    before = float(mesh.edges_unique_length[hand_edges].mean())

    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(vertex_matrix=V, face_matrix=np.asarray(mesh.faces), v_scalar_array=hand.astype(np.float64)))
    ms.compute_selection_by_scalar_per_vertex(minq=0.5, maxq=1.0)
    ms.compute_selection_transfer_vertex_to_face(inclusive=False)
    ms.meshing_isotropic_explicit_remeshing(iterations=6, selectedonly=True, targetlen=pymeshlab.PureValue(target),
                                            maxsurfdist=pymeshlab.PureValue(target * 0.25), featuredeg=60)
    out = ms.current_mesh()
    result = trimesh.Trimesh(out.vertex_matrix(), out.face_matrix(), process=True)
    result.export(args.output)
    report = dict(body_edge_mm=round(target * 1000, 2), hand_edge_mm_before=round(before * 1000, 2),
                  faces_before=len(mesh.faces), faces_after=len(result.faces), watertight=bool(result.is_watertight), pieces=len(result.split(only_watertight=False)))
    print(json.dumps(report))
    if args.report:
        open(args.report, "w").write(json.dumps(report))


if __name__ == "__main__":
    main()
