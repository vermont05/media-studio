# Media Studio

One studio for pictures, video, character swaps, music, voices, 3D objects and rigged characters, installed the
same way on every box. The GPU decides the settings: the RTX 5060 Ti gets the best quality, 8 GB cards get
smaller sizes and fewer steps.

```
app/        the studio you open in the browser: server, web UI, one module per tab
engines/    the heavy GPU code, one folder per engine (each: source.toml, patches/, workers/, lock/)
  wangp/      image, video (8 GB), swap, music, voice, object texturing     (Wan2GP, vermont05/WanGP)
  hunyuan3d/  multi-view shapes, mesh thumbnails / OBJ export / turning     (Hunyuan3D-2)
  ltx/        video on the 16 GB card                                      (LTX-2 official pipeline)
  pixal3d/    characters from one picture                                  (Pixal3D + TRELLIS.2)
  characters/ sheet -> A-pose -> 3D -> rig -> Mixamo clips (the turnaround pipeline)
env/        the GPU settings: 5060ti.toml (lianli), 5060.toml (jonsbo), 7600m.toml (em680)
install.sh  ./install.sh [5060ti|5060|7600m] [--reuse]
docs/       INSTALL.md (what gets installed from where), API.md (the HTTP API), DESIGN.md (UI rules)
```

## Install

```bash
git clone git@github.com:vermont05/media-studio.git ~/media-studio
cd ~/media-studio
./install.sh            # detects the GPU; or name it: ./install.sh 7600m
systemctl --user enable --now media-studio media-studio-characters
# open http://<box>:8091
```

On a box that already has the engines (lianli, em680), `./install.sh --reuse` links the existing checkouts,
venvs and model files instead of downloading them again. Details, requirements and what is pinned where:
[docs/INSTALL.md](docs/INSTALL.md).

## Configuration

Two files, merged in this order (later wins):

1. `env/<gpu>.toml` (in git): memory profile, VRAM floor, which engines to install, and per module how hard
   to work: `[video]` engine/size/steps, `[swap]` size/steps/LoRA, `[characters]`, plus `[process_env]` for the
   engine processes (the ROCm settings on AMD).
2. `studio.toml` (on the box, written by the installer, not in git): `env = "..."`, name, port, data folder,
   the LLM server, and anything you want to override for this one box.

| | 5060ti (16 GB) | 5060 (8 GB) | 7600m (8 GB AMD) |
|---|---|---|---|
| video | LTX-2 official, 1280x704 | LTX Q4 GGUF in WanGP, 832x480 | same + AMD GGUF kernels |
| swap (2 s clip) | 832x480, 20 steps, ~428 s | 832x480, 20 steps, ~406 s* | 640x368, 6 steps + lightx2v, ~470 s |
| characters | everything | everything | shape only (no ROCm rig venvs yet) |

\* measured on the 5060 Ti with VRAM held to 7.5 GB free.

## Using it from code

Everything the UI does is plain HTTP + JSON: `GET /api/modules` says what this box can do,
`POST /api/jobs` starts work, `GET /api/jobs/<id>` reports it. See [docs/API.md](docs/API.md).
