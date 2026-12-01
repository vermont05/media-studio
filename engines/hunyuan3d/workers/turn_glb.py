#!/usr/bin/env python
"""A GLB turned about the vertical axis, in place (the studio's "Turn" buttons).

  turn_glb.py MODEL.glb DEGREES       (90, 180 or 270)

Run with a python that has trimesh (the thumbnails' python). The same steps the turnaround app's
yaw_files uses: the turn matrix is baked into the vertices (no node transforms left), the file keeps its
textures, and every mesh is written back with smooth vertex normals (its own, area-weighted, shared by
vertices at the same position) — without them a viewer shades each triangle flat and the model looks
crumpled at the seams.

The file is rewritten in place only when the script ends well: a model that can't be read keeps its file.
"""
import sys
from pathlib import Path

import numpy as np
import trimesh


def smooth_normals(mesh):
    """The mesh's smooth vertex normals, straight from its vertices (the app's export_smooth)."""
    vertices, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    unique, inverse = np.unique(np.round(vertices, 6), axis=0, return_inverse=True)
    del unique
    inverse = inverse.ravel()
    cross = np.cross(vertices[faces[:, 1]] - vertices[faces[:, 0]], vertices[faces[:, 2]] - vertices[faces[:, 0]])
    total = np.zeros((int(inverse.max()) + 1, 3))
    for corner in range(3):
        np.add.at(total, inverse[faces[:, corner]], cross)
    normals = total[inverse]
    mesh.vertex_normals = normals / np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-12)


def main():
    source, degrees = Path(sys.argv[1]), int(sys.argv[2])
    if degrees not in (90, 180, 270):
        raise SystemExit("turn by 90, 180, or 270 degrees")
    angle = np.radians(degrees)
    turn = np.eye(4)
    turn[0, 0], turn[0, 2], turn[2, 0], turn[2, 2] = np.cos(angle), np.sin(angle), -np.sin(angle), np.cos(angle)
    scene = trimesh.load(source, process=False)   # the nodes as they are: a rigged GLB keeps its rig in this pass
    meshes = scene.dump(concatenate=False) if isinstance(scene, trimesh.Scene) else [scene]
    if not meshes:
        raise SystemExit("this file holds no mesh to turn")
    for mesh in meshes:
        mesh.apply_transform(turn)
        smooth_normals(mesh)
    temp = source.with_suffix(".turning.glb")
    trimesh.Scene(meshes).export(temp, include_normals=True)
    temp.replace(source)
    print(f"turned {source.name} by {degrees} degrees ({sum(len(mesh.faces) for mesh in meshes)} faces)")


if __name__ == "__main__":
    main()
