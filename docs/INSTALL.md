# Installing Media Studio

`./install.sh` does everything below. This page says what it installs, from where, at which commit, so a box can
be rebuilt by hand or debugged when a step fails. Re-running the installer is safe; finished steps are skipped (a venv counts as finished once
`.media-studio-installed` is written in it; one cut off mid-install is rebuilt).

Package indexes besides PyPI (CUDA): `download.pytorch.org/whl/cu130` (torch) and ONNX Runtime's
`onnxruntime-cuda-13` feed (PyPI's `onnxruntime-gpu` is built for CUDA 12). Source-only extensions that compile
against torch (`torch-cluster`) are built after the rest of the lock, without build isolation.

## 1. The box

| | needed for |
|---|---|
| Ubuntu 24.04+ (tested on 26.04), python3 ≥ 3.11 | the studio server (stdlib only) |
| `git`, `curl`, `ffmpeg` | everything |
| `libopengl0` (`libOpenGL.so.0`) | pymeshlab's file plugins: closing character shapes (hunyuan3d venv); desktop installs have it, a minimal one (em680) may not |
| [`uv`](https://docs.astral.sh/uv/): `curl -LsSf https://astral.sh/uv/install.sh \| sh` | every engine venv |
| 32 GB RAM | the 14B models are streamed from RAM on 8 GB cards; stop other RAM users (iGPU LLMs) during big jobs |
| NVIDIA: driver ≥ 595, a CUDA 13.x toolkit in `/usr/local/cuda-13.*` (NVIDIA's apt repo, `cuda-toolkit-13-1`), `gcc-12` | Pixal3D's compiled extensions, torch-cluster. Ubuntu's own `nvidia-cuda-toolkit` is CUDA 12 and won't do; the installer picks the newest `/usr/local/cuda-13.*` even when a CUDA 12 `nvcc` is first on PATH |
| AMD: ROCm (TheRock) for gfx1102 | see "AMD" below |
| Google Chrome (`/usr/bin/google-chrome`, or `CHROME_PATH`) | the characters engine's rig export (headless) |
| SSH key registered on GitHub (vermont05) | cloning this private repo |
| ~300 GB free disk (16 GB card), ~150 GB (8 GB cards) | model files |

## 2. This repo

```bash
git clone git@github.com:vermont05/media-studio.git ~/media-studio && cd ~/media-studio
./install.sh [5060ti|5060|7600m] [--reuse] [--only wangp,hunyuan3d] [--name NAME] [--port 8091]
```

The env file's `[install]` table lists which engines a GPU gets and whether it's `cuda` or `rocm`.

## 3. What each engine pulls (pins are in `engines/<engine>/source.toml`)

| engine | upstream | commit | venv | models |
|---|---|---|---|---|
| wangp | github.com/vermont05/WanGP, branch `media-studio` (upstream 717ccee + em680's ROCm commits) | `722e5a6` | py3.11, `lock/cuda.txt` or `lock/rocm.txt`; AMD adds `kernels-hip/*.whl` | downloaded by WanGP on first use into `upstream/ckpts` (Animate 14B int8 18 GB, lightx2v LoRA 0.7 GB, LTX Q4 13 GB, Z-Image, Qwen Image, ACE-Step, OmniVoice, Qwen3-TTS, SAM3, …) |
| hunyuan3d | github.com/Tencent-Hunyuan/Hunyuan3D-2 | `f8db630` | py3.11, `lock/cuda.txt`, + `pip install -e upstream` | Hunyuan3D-2mv, downloaded on first use |
| ltx (16 GB only) | github.com/Lightricks/LTX-2 | `e98f6d9` | `uv sync --frozen --extra natten` | LTX-2.5 distilled pack (~66 GB) from HF Lightricks/LTX-2.5 |
| pixal3d | github.com/TencentARC/Pixal3D (CUDA `f7cf384`, AMD `8d035fb`) + github.com/microsoft/TRELLIS.2 `75fbf01`; patch `patches/0001-local-model-paths.patch` | see left | py3.12 (CUDA) / py3.11 (AMD); then `build-extensions-cuda.sh` (nvdiffrast v0.4.0, CuMesh `12289e1`, FlexGEMM `6dd94a8`, o-voxel, natten 0.21.0, all C++20) or `build-extensions-rocm.sh` | HF TencentARC/Pixal3D (~23 GB), DINOv3, MoGe-2, BiRefNet: first run |
| characters | its code is in `workers/` (the turnaround pipeline) and `rig-runner/` | — | `.venv-mia` (`lock/mia-cuda.txt`), `.venv-blender` (`lock/blender-cuda.txt`); Node 24.22.2 into `node/` | Make-It-Animatable `8fb5138` (+ its HF weights), pytorch3d `75ebeea` (source), Mesh2Motion `fd9fdeb` + `patches/mesh2motion-0001-local.patch`, built with `npm run build` |

Never in git (licences), copied by hand:
- **MANO** hand model → `engines/characters/mano/` (register at mano.is.tue.mpg.de; non-commercial).
- **Mixamo clip library** → `engines/characters/mixamo/` (private).

## 4. The box's own files

- `studio.toml`: written once by the installer (env, name, port, data folder, LLM server, characters app URL).
- `~/.config/systemd/user/media-studio.service` and `media-studio-characters.service`.
  `systemctl --user enable --now media-studio media-studio-characters`. The studio is on `port`, the
  characters app on `port + 1`.

## 5. Reusing an existing box (`--reuse`)

lianli and em680 already have every checkout, venv and 100+ GB of models. `--reuse` links them into
`engines/*/` instead of downloading: `~/Wan2GP`, `~/Hunyuan3D-2` (em680: `~/turnaround`), `~/LTX-2`,
`~/pixal3d-native` (em680: `~/src/pixal3d`), `~/src/Make-It-Animatable`, `~/src/mia-env`, `~/rig-blender/.venv`,
`~/src/pytorch3d`, `~/src/mesh2motion-app`, `~/opt/node`, `~/src/mano`, `~/src/mixamo-clips`.
A linked checkout keeps its own commit; the installer prints a note when it differs from the pin.

## 6. AMD (7600m)

em680 is the reference AMD box; it installs with `--reuse`. Its torch is `2.15.0+rocm7.14` (TheRock), and the
GGUF HIP kernel wheel in `engines/wangp/kernels-hip/` is built for exactly that torch. A fresh AMD box will need
the ROCm torch AMD publishes then (`https://stable.repo.amd.com/rocm/whl-next/`, `torch[device-gfx1102]`) and the
wheel rebuilt for it (`kernels-hip/BUILD.md`). That path has not been run end to end yet.

Box-specific AMD settings go in `studio.toml`:
```toml
[process_env]
ROCR_VISIBLE_DEVICES = "1"     # em680: the eGPU is device 1
LTX_GEMMA_IGPU = "/home/vermont/models/gemma-3-12b-qat/gemma-3-12b-it-qat-Q4_0.gguf"   # text encoder on the iGPU
```
and nothing else may hold much system RAM during a swap: on em680 stop `qwen35b-igpu.service` (14 GB of iGPU
memory) and `bonsai-egpu.service` first, or the swap pages and runs 1.6x slower.

## 7. Checking an install

```bash
cd ~/media-studio/app
for t in smoke lineage residency oneshot scenes voice turn_glb; do python3 tests/${t}*.py | tail -1; done
python3 tests/e2e/run_all.py          # click-through of every tab with fake engines (~8 min)
curl -s localhost:8091/api/modules | python3 -m json.tool | grep -E '"(title|runnable|reason)"'
```
