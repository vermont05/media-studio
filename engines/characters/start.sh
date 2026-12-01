#!/usr/bin/env bash
# Starts the characters app (workers/app/server.py, the turnaround pipeline) on PORT, wired to the other engines.
# media-studio-characters.service runs this; the studio talks to it as [services.turnaround] in studio.toml.
#   engines/characters/start.sh [PORT]      (default 8092)
set -euo pipefail
E="$(cd "$(dirname "$0")" && pwd)"; R="$(dirname "$(dirname "$E")")"; PORT="${1:-8092}"
EN="$R/engines"

# The env file's [characters] table and [process_env], merged with studio.toml, as shell exports.
eval "$(cd "$R/app" && python3 - <<'PY'
import shlex
from studio import config
c = config.load()
ch = config.section(c, "characters")
out = {**c.get("process_env", {}), "TURNAROUND_MIN_FREE_VRAM_MIB": str(ch.get("min_free_vram_mib", c["min_free_vram_mib"]))}
for k, v in out.items():
    print(f"export {k}={shlex.quote(str(v))}")
PY
)"

export TURNAROUND_WAN_DIR="$EN/wangp/upstream"          TURNAROUND_PAINT_PYTHON="$EN/wangp/.venv/bin/python"
export TURNAROUND_HY3DGEN_DIR="$EN/hunyuan3d/upstream"  TURNAROUND_SHAPE_PYTHON="$EN/hunyuan3d/.venv/bin/python"
export TURNAROUND_PIXAL3D_DIR="$EN/pixal3d/workers"      TURNAROUND_NATIVE_PYTHON="$EN/pixal3d/.venv/bin/python"
export TURNAROUND_PIXAL3D_PYTHON="$EN/pixal3d/.venv/bin/python"   # the name app/server.py reads (NATIVE_PYTHON is the workers')
export TURNAROUND_LTX_DIR="$EN/ltx/upstream"
export TURNAROUND_MEDIA_WORKERS="$EN/wangp/workers"
export TURNAROUND_MIA_DIR="$E/make-it-animatable"       TURNAROUND_RIG_PYTHON="$E/.venv-mia/bin/python"
export TURNAROUND_PYTORCH3D_DIR="$E/pytorch3d"          TURNAROUND_BLENDER_PYTHON="$E/.venv-blender/bin/python"
export TURNAROUND_RIG_DIR="$E/mesh2motion/dist"         TURNAROUND_M2M_TEMPLATE="$E/mesh2motion/static/assets/human/model.glb"
export TURNAROUND_NODE="$E/node/bin/node"               TURNAROUND_RIG_EXPORT="$E/rig-runner/rig_export.mjs"
export TURNAROUND_MANO_DIR="$E/mano"                    TURNAROUND_MIXAMO_CLIPS="$E/mixamo"
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-0}" PYTHONUNBUFFERED=1
cd "$E/workers"
exec "$EN/hunyuan3d/.venv/bin/python" app/server.py --port "$PORT"
