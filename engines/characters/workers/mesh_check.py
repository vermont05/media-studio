#!/usr/bin/env python
"""Is a model still whole? Count its separate pieces, holes and non-manifold edges.

    python mesh_check.py MODEL.glb                 # print the counts as JSON
    python mesh_check.py SOURCE.glb RESULT.glb     # also fail (exit 1) when RESULT has more holes or pieces than SOURCE

Vertices at the same position are welded first (texture seams split them in the file without opening the surface).
A hole is a loop of edges used by only one triangle; a non-manifold edge is used by three or more. The two-file form
guards a step that should never change the surface (rigging): if the result opened holes or split off pieces the
source didn't have, it says where. Plain numpy + scipy.
"""
import json
import sys

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
from glb_textures import read_glb   # noqa: E402
from seam_cut import accessor        # noqa: E402


def surface(path):
    """(positions, triangles) of every mesh primitive in a GLB, node transforms ignored (the pipeline bakes them)."""
    doc, binary = read_glb(path)
    points, faces, offset = [], [], 0
    for mesh in doc.get("meshes", []):
        for prim in mesh["primitives"]:
            if prim.get("mode", 4) != 4 or "POSITION" not in prim["attributes"]:
                continue
            P = accessor(doc, binary, prim["attributes"]["POSITION"]).astype(np.float64)
            F = (accessor(doc, binary, prim["indices"]).reshape(-1, 3).astype(np.int64) if "indices" in prim
                 else np.arange(len(P)).reshape(-1, 3))
            points.append(P); faces.append(F + offset); offset += len(P)
    return np.concatenate(points), np.concatenate(faces)


def check(path):
    P, F = surface(path)
    _, weld = np.unique(np.round(P, 6), axis=0, return_inverse=True)
    weld = weld.ravel()
    Fw = weld[F]
    Fw = Fw[(Fw[:, 0] != Fw[:, 1]) & (Fw[:, 1] != Fw[:, 2]) & (Fw[:, 0] != Fw[:, 2])]
    n = int(weld.max()) + 1
    edges = np.sort(np.r_[Fw[:, [0, 1]], Fw[:, [1, 2]], Fw[:, [2, 0]]], axis=1)
    unique, count = np.unique(edges, axis=0, return_counts=True)
    open_edges = unique[count == 1]
    used = np.unique(Fw.ravel())
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n, n))
    _, piece = connected_components(graph, directed=False)
    pieces = np.unique(piece[used])
    holes = 0
    if len(open_edges):
        loops = coo_matrix((np.ones(len(open_edges)), (open_edges[:, 0], open_edges[:, 1])), shape=(n, n))
        _, loop = connected_components(loops, directed=False)
        holes = len(np.unique(loop[np.unique(open_edges.ravel())]))
    U = np.zeros((n, 3)); U[weld] = P
    where = U[np.unique(open_edges.ravel())] if len(open_edges) else np.zeros((0, 3))
    return {"triangles": int(len(Fw)), "pieces": int(len(pieces)), "open_edges": int(len(open_edges)), "holes": int(holes),
            "non_manifold_edges": int((count > 2).sum()),
            "holes_at": None if not len(where) else [where.min(0).round(3).tolist(), where.max(0).round(3).tolist()]}


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    first = check(sys.argv[1])
    if len(sys.argv) == 2:
        print(json.dumps(first))
        sys.exit(0)
    second = check(sys.argv[2])
    print(json.dumps({"source": first, "result": second}))
    problems = []
    if second["open_edges"] > first["open_edges"]:
        problems.append(f"{second['holes'] - first['holes']} new hole(s), {second['open_edges'] - first['open_edges']} open edges, "
                        f"around {second['holes_at']}")
    if second["pieces"] > first["pieces"]:
        problems.append(f"{second['pieces'] - first['pieces']} piece(s) split off")
    if problems:
        sys.exit("mesh_check: the result is no longer whole: " + "; ".join(problems))
