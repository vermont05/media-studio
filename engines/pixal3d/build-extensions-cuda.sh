#!/usr/bin/env bash
# Builds Pixal3D's compiled extensions into engines/pixal3d/.venv on an NVIDIA box (install.py runs this once).
# The recipe from lianli's install log (workers/NOTES.md): torch 2.14 headers need C++20 where the projects pin
# C++17, o-voxel needs Eigen, natten 0.21.0's CMake pins C++17 too. Needs nvcc (CUDA 13.x) and gcc-12.
# ENGINE = engines/pixal3d, PY = its venv python (both set by install.py).
set -euo pipefail
: "${ENGINE:?}" "${PY:?}"
B="$ENGINE/build"; mkdir -p "$B"; LOG="$B/build.log"; : > "$LOG"
export CUDA_HOME="${CUDA_HOME:-$(dirname "$(dirname "$(command -v nvcc)")")}"
export TORCH_CUDA_ARCH_LIST="${TORCH_CUDA_ARCH_LIST:-12.0}"   # RTX 50xx (sm_120)
export CC="${CC:-gcc-12}" CXX="${CXX:-g++-12}"
pipi() { uv pip install -p "$PY" --no-build-isolation --no-deps "$@" >> "$LOG" 2>&1 || { echo "FAILED: $*  (see $LOG)"; exit 1; }; }
clone() { [ -d "$B/$2" ] || git clone -q --recursive "$1" "$B/$2"; git -C "$B/$2" checkout -q "$3"; git -C "$B/$2" submodule update -q --init --recursive; }
cpp20() { sed -i 's/-std=c++17/-std=c++20/g' "$1"; }

echo "== nvdiffrast v0.4.0";  clone https://github.com/NVlabs/nvdiffrast.git nvdiffrast v0.4.0; pipi "$B/nvdiffrast"
echo "== CuMesh";             clone https://github.com/JeffreyXiang/CuMesh.git CuMesh 12289e1062f0; cpp20 "$B/CuMesh/setup.py"; pipi "$B/CuMesh"
echo "== FlexGEMM";           clone https://github.com/JeffreyXiang/FlexGEMM.git FlexGEMM 6dd94a8; cpp20 "$B/FlexGEMM/setup.py"; pipi "$B/FlexGEMM"
echo "== o-voxel"
rm -rf "$B/o-voxel"; cp -r "$ENGINE/trellis2/o-voxel" "$B/o-voxel"
[ -d "$B/o-voxel/third_party/eigen/Eigen" ] || git clone -q --depth 1 -b 3.4.0 https://gitlab.com/libeigen/eigen.git "$B/o-voxel/third_party/eigen"
sed -i '/cumesh.*git+/d' "$B/o-voxel/pyproject.toml"; cpp20 "$B/o-voxel/setup.py"; pipi "$B/o-voxel"
echo "== natten 0.21.0 (the NAF upsampler needs it)"
rm -rf "$B/natten"; mkdir -p "$B/natten"
"$PY" -m pip download --no-deps --no-binary :all: natten==0.21.0 -d "$B/natten" >> "$LOG" 2>&1 || uv pip download natten==0.21.0 --no-binary natten -d "$B/natten" >> "$LOG" 2>&1
tar xzf "$B"/natten/natten-0.21.0.tar.gz -C "$B/natten"
sed -i 's/set(CXX_STD "17")/set(CXX_STD "20")/' "$B/natten/natten-0.21.0/csrc/CMakeLists.txt"
NATTEN_CUDA_ARCH="$TORCH_CUDA_ARCH_LIST" pipi "$B/natten/natten-0.21.0"
"$PY" -c "import nvdiffrast, cumesh, flex_gemm, o_voxel, natten; print('pixal3d extensions OK')"
