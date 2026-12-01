#!/usr/bin/env python
"""Delete the loose bits floating around a model.

    python drop_floaters.py MODEL.glb

Pixal3D sometimes scatters small fragments around thin, outstretched limbs (a Goku A-pose: 89 of them, 5,584 vertices,
clear of the body). They show as specks of texture beside the arms and fly about in every clip. A piece (welded
across texture seams) that lies more than FLOAT_GAP of the height away from the main body everywhere is dropped; small
parts touching or inside the body (eyes, buttons, a crown) stay. Writes in place with textures, UVs and normals kept.
"""
import json
import sys

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

FLOAT_GAP = 0.005   # of the height


def count(path):
    """How many floating fragments the model has (without changing it)."""
    return main(path, dry=True)["floaters"]


def main(path, dry=False):
    scene = trimesh.load(path, process=False)
    meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
    allV = np.concatenate([np.asarray(m.vertices) for m in meshes])
    _, inv = np.unique(np.round(allV, 6), axis=0, return_inverse=True)
    inv = inv.ravel()
    starts = np.cumsum([0] + [len(m.vertices) for m in meshes])
    faces = [inv[np.asarray(m.faces) + starts[i]] for i, m in enumerate(meshes)]
    F = np.concatenate(faces)
    n = int(inv.max()) + 1
    e = np.r_[F[:, [0, 1]], F[:, [1, 2]]]
    _, lab = connected_components(coo_matrix((np.ones(len(e)), (e[:, 0], e[:, 1])), shape=(n, n)), directed=False)
    U = np.zeros((n, 3)); U[inv] = allV
    used = np.unique(F)
    sizes = np.bincount(lab[used], minlength=lab.max() + 1)
    main_piece = int(sizes.argmax())
    tree = cKDTree(U[used[lab[used] == main_piece]])
    gap = FLOAT_GAP * float(np.ptp(allV[:, 1]))
    floating = set()
    for piece in np.flatnonzero(sizes):
        if piece == main_piece:
            continue
        if tree.query(U[used[lab[used] == piece]])[0].min() > gap:
            floating.add(int(piece))
    if not floating or dry:
        return {"floaters": len(floating)}
    dropped = 0
    for mesh, fw in zip(meshes, faces):
        keep = ~np.isin(lab[fw[:, 0]], list(floating))
        dropped += int((~keep).sum())
        mesh.update_faces(keep)
        mesh.remove_unreferenced_vertices()
    trimesh.Scene(meshes).export(path, include_normals=True)
    return {"floaters": len(floating), "triangles_dropped": dropped}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print("drop_floaters: " + json.dumps(main(sys.argv[1])))
