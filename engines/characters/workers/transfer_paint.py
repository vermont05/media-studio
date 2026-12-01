#!/usr/bin/env python
"""Copy paint from the original textured model onto a reshaped copy. Usage: transfer_paint.py ORIGINAL.glb NEW.glb OUT.glb

After the hands are replaced, the new mesh is painted again to get its own texture layout, but the paint step projects the
drawings, and wherever the new hands and arms no longer line up with the drawn ones, the drawn arm lands on whatever is
behind it (skin colour on the hips and shorts). The rest of the body is unchanged, so for every texel of NEW whose surface
point lies on the original surface (within --max-dist), this takes the original's colour at that point instead. Texels on
new surface (the new fingers) keep the new paint, for paint_hands.py to clean up.
"""
import argparse, json

import numpy as np, trimesh
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.spatial import cKDTree


def texture_of(mesh):
    mat = mesh.visual.material
    return (mat.baseColorTexture if hasattr(mat, "baseColorTexture") else mat.image).convert("RGB")


def load(path):
    scene = trimesh.load(path, process=False)
    name, mesh = next(iter(scene.geometry.items()))
    verts = trimesh.transform_points(mesh.vertices, scene.graph.get(name)[0]) if name in scene.graph.nodes else mesh.vertices
    return scene, mesh, np.asarray(verts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original"); parser.add_argument("new"); parser.add_argument("output")
    parser.add_argument("--max-dist", type=float, default=0.04, help="surface points further than this from the original keep the new paint")
    parser.add_argument("--samples", type=int, default=4_000_000)
    args = parser.parse_args()

    _, old, old_v = load(args.original)
    old_tex = np.array(texture_of(old)); oH, oW = old_tex.shape[:2]
    old_m = trimesh.Trimesh(old_v, old.faces, process=False)
    # Dense colour samples on the original surface: position, normal and the texel under each.
    pts, fid = trimesh.sample.sample_surface_even(old_m, args.samples, seed=0) if "seed" in trimesh.sample.sample_surface_even.__code__.co_varnames \
        else trimesh.sample.sample_surface_even(old_m, args.samples)
    bary = trimesh.triangles.points_to_barycentric(old_m.triangles[fid], pts)
    uv = np.einsum("ij,ijk->ik", bary, old.visual.uv[old.faces[fid]])
    px = np.clip(np.round(uv[:, 0] * (oW - 1)).astype(int), 0, oW - 1); py = np.clip(np.round((1 - uv[:, 1]) * (oH - 1)).astype(int), 0, oH - 1)
    old_col = old_tex[py, px].astype(np.float32); old_n = old_m.face_normals[fid]
    tree = cKDTree(pts)

    scene, new, new_v = load(args.new)
    tex = texture_of(new); W, H = tex.size; img = np.array(tex).astype(np.float32)
    nuv = np.c_[new.visual.uv[:, 0] * (W - 1), (1 - new.visual.uv[:, 1]) * (H - 1)]
    # Which face covers each texel.
    ids = Image.new("I", (W, H), -1); d = ImageDraw.Draw(ids)
    for f, tri in enumerate(new.faces):
        d.polygon([tuple(nuv[v]) for v in tri], fill=f)
    ids = np.array(ids)
    # Let faces reach a few texels past their UV edges, so seams sample the right surface too.
    holes = ids < 0
    near_idx = ndimage.distance_transform_edt(holes, return_distances=False, return_indices=True)
    grown = ids[near_idx[0], near_idx[1]]
    dist_px = ndimage.distance_transform_edt(holes)
    ids = np.where(dist_px <= 3, grown, -1)
    yy, xx = np.nonzero(ids >= 0); f = ids[yy, xx]
    # Each texel's 3D point, from the barycentric position of its pixel in the face's UV triangle.
    tri_uv = nuv[new.faces[f]]
    b = trimesh.triangles.points_to_barycentric(np.c_[tri_uv, np.zeros((len(f), 3, 1))], np.c_[xx, yy, np.zeros(len(f))])
    b = np.clip(b, 0, None); b /= b.sum(1, keepdims=True)
    P = np.einsum("ij,ijk->ik", b, new_v[new.faces[f]])
    good = np.isfinite(P).all(axis=1)                 # degenerate UV triangles give no position; leave those texels alone
    yy, xx, f, P = yy[good], xx[good], f[good], P[good]
    new_n = trimesh.Trimesh(new_v, new.faces, process=False).face_normals[f]
    dd, nn = tree.query(P, k=6)
    ok_n = np.einsum("ijk,ik->ij", old_n[nn], new_n) > 0.2                          # same side of a thin part
    dd = np.where(ok_n, dd, np.inf)
    best = dd.argmin(1); bd = dd[np.arange(len(P)), best]
    take = bd < args.max_dist
    img[yy[take], xx[take]] = old_col[nn[np.arange(len(P)), best]][take]
    out_tex = Image.fromarray(np.clip(img, 0, 255).astype(np.uint8))
    mat = new.visual.material
    if hasattr(mat, "baseColorTexture"):
        mat.baseColorTexture = out_tex
    else:
        mat.image = out_tex
    scene.export(args.output)
    print(json.dumps(dict(texels=int(len(P)), copied=round(float(take.mean()), 3))))


if __name__ == "__main__":
    main()
