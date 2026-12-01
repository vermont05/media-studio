#!/usr/bin/env bash
# Builds Pixal3D's extensions as HIP code (gfx1102) into engines/pixal3d/.venv. Recorded from em680
# (rocm/build_ext.sh, rocm/build_env.sh: TheRock hipcc); em680 itself installs with --reuse, so this path has
# not been run on a fresh AMD box. natten and nvdiffrast are replaced by pure-torch shims (rocm/shims).
set -euo pipefail
: "${ENGINE:?}" "${PY:?}"
B="$ENGINE/build"; mkdir -p "$B"; LOG="$B/build.log"; : > "$LOG"
export ROCM_HOME="${ROCM_HOME:-/opt/rocm}"
inc="\"-isystem\", \"$ROCM_HOME/include\""
pipi() { uv pip install -p "$PY" --no-build-isolation --no-deps "$@" >> "$LOG" 2>&1 || { echo "FAILED: $*  (see $LOG)"; exit 1; }; }
rocmify() { grep -q isystem "$1" || sed -i "s/-std=c++17/-std=c++20/g; s|\"nvcc\": \[|\"nvcc\": [$inc, \"-std=c++20\", |; s|\"cxx\": \[|\"cxx\": [$inc, \"-std=c++20\", |" "$1"; }
SP=$("$PY" -c "import site;print(site.getsitepackages()[0])")

echo "== CuMesh (visualbruno's HIP-friendly fork + em680's patch)"
[ -d "$B/CuMesh" ] || git clone -q --recursive https://github.com/visualbruno/CuMesh.git "$B/CuMesh"
git -C "$B/CuMesh" checkout -q d10e54c; git -C "$B/CuMesh" apply "$ENGINE/patches/cumesh-rocm.patch" || true
(cd "$B/CuMesh" && GPU_ARCHS=gfx1102 pipi .)
echo "== FlexGEMM"
[ -d "$B/FlexGEMM" ] || git clone -q --recursive https://github.com/JeffreyXiang/FlexGEMM.git "$B/FlexGEMM"
git -C "$B/FlexGEMM" checkout -q 6dd94a8; rocmify "$B/FlexGEMM/setup.py"; pipi "$B/FlexGEMM"
CFG="$SP/flex_gemm/kernels/triton/spconv/config.py"
grep -q 'torch.version, "hip"' "$CFG" || { sed -i '1s/^/import torch\n/' "$CFG"; sed -i 's/^allow_tf32 = True$/allow_tf32 = not getattr(torch.version, "hip", None)  # TF32 is NVIDIA-only/' "$CFG"; }
echo "== o-voxel"
git -C "$ENGINE/trellis2" submodule update -q --init --recursive
rm -rf "$B/o-voxel"; cp -r "$ENGINE/trellis2/o-voxel" "$B/o-voxel"
sed -i '/cumesh.*git+/d' "$B/o-voxel/pyproject.toml"; rocmify "$B/o-voxel/setup.py"; pipi "$B/o-voxel"
echo "== natten / nvdiffrast shims"
cp -r "$ENGINE/rocm/shims/natten" "$ENGINE/rocm/shims/nvdiffrast" "$SP/"
"$PY" -c "import torch, cumesh, flex_gemm, o_voxel; print('pixal3d extensions OK (ROCm)')"
