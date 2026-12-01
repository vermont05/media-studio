#!/usr/bin/python3 -I
"""One tiny real .glb (a colored box) via trimesh — run with the Hunyuan3D-2 venv's python.

The fake 3D workers shell out to this so the fake mesh files are real glTF binaries the browser's
GLTFLoader can parse.  argv: make_glb.py <out.glb>
"""
import sys

import numpy as np
import trimesh


def main():
    out = sys.argv[1]
    mesh = trimesh.creation.box(extents=(1.0, 1.4, 0.5))
    mesh.visual.face_colors = [int(sys.argv[2]) % 255 if len(sys.argv) > 2 else 180, 90, 120, 255]
    mesh.export(out, file_type="glb")


main()
