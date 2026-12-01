#!/usr/bin/env bash
# Builds Pixal3D's compiled extensions into engines/pixal3d/.venv on an NVIDIA box (install.py runs this once).
# The recipe from lianli's install log (workers/NOTES.md): torch 2.14 headers need C++20 where the projects pin
# C++17, o-voxel needs Eigen, natten 0.21.0's CMake pins C++17 too. Needs nvcc (CUDA 13.x) and gcc-12.
# ENGINE = engines/pixal3d, PY = its venv python (both set by install.py).
set -euo pipefail
: "${ENGINE:?}" "${PY:?}"
B="$ENGINE/build"; mkdir -p "$B"; LOG="$B/build.log"; : > "$LOG"
# The CUDA toolkit must match torch's major version (13): a box can have Ubuntu's CUDA 12 nvcc first on PATH
# (jonsbo: /usr/bin/nvcc) next to NVIDIA's /usr/local/cuda-13.x. Newest matching /usr/local/cuda-* wins.
TORCH_CUDA="$("$PY" -c 'import torch; print(torch.version.cuda)')"
if [ -z "${CUDA_HOME:-}" ]; then
  for d in $(ls -d /usr/local/cuda-"${TORCH_CUDA%%.*}".* 2>/dev/null | sort -V -r) "$(dirname "$(dirname "$(command -v nvcc || echo /x/x/x)")")"; do
    [ -x "$d/bin/nvcc" ] && "$d/bin/nvcc" --version | grep -q "release ${TORCH_CUDA%%.*}\." && { CUDA_HOME="$d"; break; }
  done
fi
[ -n "${CUDA_HOME:-}" ] || { echo "FAILED: no CUDA ${TORCH_CUDA%%.*}.x toolkit (nvcc) for torch's CUDA $TORCH_CUDA; install cuda-toolkit-${TORCH_CUDA%%.*}-x"; exit 1; }
export CUDA_HOME PATH="$CUDA_HOME/bin:$PATH" CUDACXX="$CUDA_HOME/bin/nvcc"   # CMake (natten) honours CUDACXX over its own nvcc search
echo "   CUDA toolkit: $CUDA_HOME (torch built with $TORCH_CUDA)"
export TORCH_CUDA_ARCH_LIST="${TORCH_CUDA_ARCH_LIST:-12.0}"   # RTX 50xx (sm_120)
export CC="${CC:-gcc-12}" CXX="${CXX:-g++-12}"
# CMake 4.x from PyPI into the venv (natten builds with CMake): Ubuntu 24.04's 3.28 test-compiles for sm_52, which
# CUDA 13 dropped. lianli built with CMake 4.2.
uv pip install -p "$PY" "cmake==4.2.3" ninja >> "$LOG" 2>&1 || { echo "FAILED: cmake/ninja into the venv"; exit 1; }
export PATH="$(dirname "$PY"):$PATH" CUDAARCHS="${TORCH_CUDA_ARCH_LIST//./}"
# Parallel compiles sized by free RAM, not cores: a CUDA template compile takes ~3 GB, and the box may be running
# other things (jonsbo's 8.6 GB chat model was OOM-killed by 8 parallel natten compiles). Keep 4 GB spare.
AVAIL_GB=$(awk '/MemAvailable/ {print int($2/1048576)}' /proc/meminfo)
JOBS=$(( (AVAIL_GB - 4) / 3 )); [ "$JOBS" -lt 1 ] && JOBS=1; [ "$JOBS" -gt 8 ] && JOBS=8
export MAX_JOBS="$JOBS" NATTEN_N_WORKERS="$JOBS" CMAKE_BUILD_PARALLEL_LEVEL="$JOBS"
echo "   parallel compiles: $JOBS (${AVAIL_GB} GB RAM available)"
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
# The source tarball straight from PyPI (pip download would try to build it, which needs torch in isolation).
curl -fsSL -o "$B/natten/natten-0.21.0.tar.gz" "$("$PY" -c "import json,urllib.request; print(next(u['url'] for u in json.load(urllib.request.urlopen('https://pypi.org/pypi/natten/0.21.0/json'))['urls'] if u['packagetype']=='sdist'))")"
tar xzf "$B"/natten/natten-0.21.0.tar.gz -C "$B/natten"
# torch 2.14 headers need C++20 (#error otherwise); natten pins 17 twice: the CXX_STD cache default (also its
# CUDA --std) and a hard-coded -std=c++17.
sed -i -e 's/set(CXX_STD "17"/set(CXX_STD "20"/' -e 's/-std=c++17/-std=c++20/' "$B/natten/natten-0.21.0/csrc/CMakeLists.txt"
grep -q 'set(CXX_STD "20"' "$B/natten/natten-0.21.0/csrc/CMakeLists.txt" || { echo "FAILED: natten's C++ standard line has changed; patch it by hand"; exit 1; }
NATTEN_CUDA_ARCH="$TORCH_CUDA_ARCH_LIST" pipi "$B/natten/natten-0.21.0"
"$PY" -c "import nvdiffrast, cumesh, flex_gemm, o_voxel, natten; print('pixal3d extensions OK')"
