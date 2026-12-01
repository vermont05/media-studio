#!/usr/bin/env python
"""A GLB as a ZIP of OBJ + MTL + texture images (the form Mixamo and most 3D tools take).

  obj_zip.py MODEL.glb OUT.zip

Run with a python that has trimesh (the thumbnails' python). The model's parts are joined into one mesh in world space;
textures are written next to model.obj/model.mtl inside the ZIP. A skinned/animated GLB comes out in its rest pose.
"""
import sys
import zipfile
from pathlib import Path

import trimesh


def main():
    source, target = Path(sys.argv[1]), Path(sys.argv[2])
    mesh = trimesh.load(source, force="mesh", process=False)
    text, textures = trimesh.exchange.obj.export_obj(mesh, include_normals=True, include_texture=True,
                                                     return_texture=True, mtl_name="model.mtl")
    temp = target.with_suffix(".part")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("model.obj", text)
        for name, data in textures.items():
            archive.writestr(name, data)
    temp.replace(target)
    print(f"{len(mesh.faces)} faces, {len(textures)} texture/material files -> {target}")


if __name__ == "__main__":
    main()
