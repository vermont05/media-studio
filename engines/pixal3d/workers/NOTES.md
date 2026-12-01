# Native Pixal3D on lianli — notes

Started 2026-11-11. Goal: run TencentARC/Pixal3D's **native** pipeline (shape + its own texture)
on lianli (RTX 5060 Ti 16 GB, CUDA), self-contained in /home/vermont/pixal3d-native/, as good as
EM680's Mesh Studio.

## What EM680 runs (from read-only GETs to http://em680.lan:8105)

- App: "Mesh Studio", FastAPI. Endpoints: `/api/removebg` (POST), `/api/jobs` (GET/POST),
  `/api/status`, `/api/jobs/{id}/log`, `/files/{id}.glb`, `/files/{id}.obj.zip`, `/files/{id}.png`.
- Job POST body schema: only `image` + `seed` (default 42). All pipeline params are fixed server-side.
- The Mewtwo picture = job `20261111-150342-72a9`, source `pasted-image-cutout.png`, seed 42,
  glb 34,661,644 B (= tasks/pixal3d-ref/em.glb), elapsed 406 s, peak VRAM 7288 MB on 8 GB GPU.
- Stages (identical for every job), with stage_times for the Mewtwo job:
  - "Loading models" 94 s
  - "Sparse structure" 34 s
  - "Shape 512" 56 s
  - "Shape 1024" 96 s
  - "Texture" 50 s
  - "GLB export" 76 s
- Log tail = exact Pixal3D/TRELLIS.2 tqdm strings:
  `Sampling HR shape SLat (proj, 1024)` (12 steps), `Sampling texture SLat (proj)` (12 steps),
  `[Inference] Extracting GLB...`, `Building BVH`, `Cleaning mesh`, `Parameterizing new mesh`,
  `Sampling attributes`, `Finalizing mesh` → o-voxel/TRELLIS.2-style GLB export (UV param + attribute sampling).
- Shape = 3-stage cascade at 512 and 1024 (matches Pixal3D's ss → shape512 → shape1024 flow cascade;
  WanGP's port comments confirm: sparse structure res 16, shape_lowres 32 (→512), shape_highres 64 (→1024/1536)).
  12 sampling steps per stage.
- EM680 saves to /home/vermont/meshgen/outputs/<id>.glb (its own server-side folder; not touched).

## lianli's current route (WanGP)

`~/Wan2GP/models/supratex/pixal3d.py` — WanGP's port of TencentARC/Pixal3D's geometry
(shape only, INT8 weights, on WanGP's TRELLIS.2 port) + SUPRA-Tex repaint for texture.
Header comment: Pixal3D flows conditioned on image via camera-aligned projection of DINOv3 features;
canonical frame = TRELLIS grid frame (Y up, camera on +Z), pixel-aligned mesh.

## Official repo (sources)

- github.com/TencentARC/Pixal3D, default branch **master** (main 404s). "[SIGGRAPH 2026] Pixal3D:
  Pixel-Aligned 3D Generation from Images", 2629 stars. Clone: `pixal3d-native/Pixal3D`.
- README: "follow the installation guide of TRELLIS.2" + `pip install -r requirements.txt` +
  natten 0.21.0 + utils3d wheel (LDYang694/Storages 20260430). Weights: HF **TencentARC/Pixal3D**.
- inference.py: args `--image --output --seed 42 --fov -1 --model_path TencentARC/Pixal3D --low_vram
  --resolution -1` (default 1536, low-VRAM default 1024; low_vram drops peak ~18→10-12 GB).
  Fixed sampler params inside run_inference: ss (12 steps, cfg 7.5, rescale 0.7, t 5),
  shape (12, 7.5, 0.5, 3), tex (12, cfg 1.0, 0.0, 3); max_num_tokens=49152; MoGe-2
  `Ruicheng/moge-2-vitl` for FOV; DINOv3 cond = `camenduru/dinov3-vitl16-pretrain-lvd1689m`
  (512/512/1024/1024 px for ss/shape512/shape1024/tex1024, NAF upsample via torch.hub valeoai/NAF).
- GLB export: `o_voxel.postprocess.to_glb(decimation_target=1_000_000, texture_size=4096,
  remesh=True, remesh_band=1, remesh_project=0)` then rotation matrix
  [[-1,0,0],[0,0,-1],[0,-1,0]] and `glb.export(..., extension_webp=True)`.
- EM680 ran the **1024** cascade (stage names Shape 512 + Shape 1024 + Texture), seed 42.
  → lianli target = same 1024 cascade for the head-to-head, optionally 1536 (16 GB allows low_vram 1536).

## Install log (lianli, /home/vermont/pixal3d-native)

- venv: `uv venv --python 3.12 .venv` (system py3.14 too new for CUDA wheels).
- GPU sm_120 (RTX 5060 Ti), driver 595.99.02, nvcc **13.1** at /usr/local/cuda-13.1, gcc-12 present.
- torch **2.14.1+cu130** + torchvision 0.29.1 from download.pytorch.org/whl/cu130 (sm_120 ✓).
- requirements.txt: conflict — MoGe(git) needs trimesh>=4.11 vs pinned 4.10.1 → installed with
  trimesh unpinned (5.2.0). Also pulled utils3d-moge (MoGe dep).
- Extensions built with `CUDA_HOME=/usr/local/cuda-13.1 TORCH_CUDA_ARCH_LIST=12.0 CC=gcc-12 CXX=g++-12`:
  - nvdiffrast v0.4.0 (NVlabs) — OK.
  - CuMesh, FlexGEMM (JeffreyXiang) — first build FAILED: torch 2.14 headers need **C++20**
    ("error C++20 or later compatible compiler is required"), setups pinned -std=c++17 →
    sed-patched setups to c++20 → built OK.
  - o-voxel (TRELLIS.2/o-voxel) — FAILED: missing `Eigen/Dense`; cloned Eigen into
    o-voxel/third_party/eigen → built OK. `import o_voxel, cumesh, nvdiffrast, flex_gemm` ✓.
- **natten IS needed** (for the NAF upsampler from torch.hub valeoai/NAF, which imports
  `natten.na2d`): `import natten` appears nowhere in the Pixal3D repo itself (ATTN_BACKEND=sdpa
  covers the flows), but `_load_naf()` pulls NAF which needs natten.
  natten 0.21.0 build FAILED (torch 2.14 needs C++20, its cmake pins c++17): extracted sdist to
  /tmp/natten_src, patched `set(CXX_STD "17")→"20"` in csrc/CMakeLists.txt, built with
  NATTEN_CUDA_ARCH="12.0" → natten 0.21.0 imports OK.
- utils3d wheel installed (LDYang694/Storages 20260430). einops needed for NAF.
- **rembg gated**: pipeline.json requests `briaai/RMBG-2.0` (403, gated on HF). run.py overrides
  `pixal3d.pipelines.rembg.BiRefNet` construction to the ungated `ZhengPeng7/BiRefNet` (same arch),
  and skips rembg entirely when the input has alpha (as preprocess_image does).
- Smoke test (2026-11-11): load + BiRefNet patch + preprocess (1084²) + MoGe-2 FOV
  (camera_angle_x=0.522 rad, distance=1.872) + sparse structure 12 steps in ~8 s @ 1.45 it/s, sdpa
  backend, flex_gemm sparse conv. GPU 5060 Ti runs the official code unmodified.
- Weights (HF, ~23 GB, download excluding `*_mv`): TencentARC/Pixal3D — 1.3B bf16 flows
  (ss 64, shape 512, shape 1024, tex 1024), fp16 decoders (ss_dec, shape_dec, tex_dec), pipeline.json
  (defaults: 12 steps, ss cfg 7.5/rescale .7/interval [.6,1]/t5, shape cfg 7.5/rescale .5/t3, tex cfg 1/t3).
  Aux: camenduru/dinov3-vitl16 (DINOv3 cond), Ruicheng/moge-2-vitl (FOV), ZhengPeng7/BiRefNet (rembg,
  loaded via AutoModel trust_remote_code), NAF upsampler via torch.hub valeoai/NAF.

## Frame / orientation

Official `inference.py` applies rot [[-1,0,0],[0,0,-1],[0,-1,0]] then exports webp textures.
EM680's `em_views.png` (mesh_thumb --views: front/left/back/right, camera at +Z) shows the face in the
front panel → EM680 ran the official export unchanged. run.py applies the **same rotation**, so its GLBs
are Y-up, facing +Z like the turnaround's frame. (verified visually 2026-11-11)

## Runner (run.py)

`run.py IMAGE OUT.glb [--seed 42] [--steps 12] [--texture-size 4096] [--faces 1000000] [--no-texture]
[--resolution 1024|1536] [--standard-vram]` — mirrors inference.py, calling pipeline internals to time
EM680's stage names; defaults = EM680/official (decimation 1M, texture 4096, 12 steps, 1024 cascade,
low_vram on to fit 16 GB). Preprocess = official `preprocess_image` (uses alpha if present, BiRefNet
rembg if not, then bbox-crop, 1024 max side) + MoGe-2 FOV — folded into "Sparse structure" seconds
(EM680 lists no separate cutout/camera stage). Ends with `{"stage":"Peak VRAM","mb":...}`.


## Integration proposal (NOT applied — note only)

Current `build_pixal3d()` (turnaround/app/server.py:232):
`pixal3d_run.py shape` (WanGP INT8, shape only) → `solidify.py in` → MANO hands →
`solidify.py out` (unwrap) → `pixal3d_run.py texture` (SUPRA-Tex repaint; bad backs) →
`solidify.py back` → `paint_hands.py`.

Proposed native flow (lianli runner, same frame: Y up, facing +Z):

1. **Shape+texture in one shot**: `run.py front.png raw_tex.glb --seed N` replaces
   `pixal3d_run.py shape` — native shape (1024 cascade, full-precision bf16, seed N) AND the
   native PBR texture (tex SLat proj, 4096² webp), pixel-aligned to the front picture.
2. **solidify.py in stays** — hands need a watertight closed surface; raw native mesh is a
   hair cloud (25k+ pieces), same as EM680's.
3. **Hands stay as-is** (MANO replace + hand_density on the watertight shape mesh — they're
   geometry-only, texture-independent).
4. **Texture after hands, natively.** Pixal3D ships `Trellis2TexturingPipeline`
   (pixal3d/pipelines/trellis2_texturing.py): it **encodes a GIVEN mesh**
   (`encode_shape_slat(mesh)` → shape SLat), samples the tex SLat conditioned on the front
   image (same proj-DINOv3 conditioning), decodes voxel PBR attrs and bakes to UV via
   `o_voxel.postprocess.to_glb`. So the modified mesh (solid+hands) gets the native texture
   from the picture directly — replaces steps 4–7 of the SUPRA-Tex chain (`solidify out`,
   `pixal3d_run.py texture`, `solidify back`, `paint_hands`). New runner mode:
   `run.py --texture-mesh shape.glb front.png out.glb`. Needs `shape_slat_encoder` +
   `tex_slat_flow_512` weights, which live in microsoft/TRELLIS.2 HF (not in TencentARC/Pixal3D);
   `tex_slat_flow_1024` + `tex_dec` are already downloaded.
   The hands get painted from the picture like the rest (the pipeline conditions on the image;
   MANO fingers are in the mesh the flow is conditioned to) — the drawn-hand repaint
   `paint_hands.py` becomes optional.
   Fallback if the encoder route misbehaves on the hand region: bake texture from the native
   raw_tex.glb onto the modified mesh by nearest-surface UV transfer (nvdiffrast), then
   repaint hands skin-tone as paint_hands.py does.

## 2026-11-11 17:02 — first full run on lianli: matches EM680
- Two earlier runs were OOM-killed (system RAM, 23.7 GB RSS on a 29 GB box): the official loader reads all four 5 GB
  flow models + four DINOv3 encoders into RAM up front. run.py now loads each model lazily (LazyModels/_Spec) and
  drops each stage's flow model + image encoder when the stage ends. Peak RSS 14.9 GB, peak VRAM 14.7 GB (low_vram).
- Bug fixed: decode_latent returns a list (mesh = ...[0]).
- Mewtwo keep-perspective A-pose (same picture as EM680 job 20261111-153351-8a78), seed 42, 1024 cascade:
  Loading 4.7 s, Sparse structure 25.9, Shape 512 16.3, Shape 1024 25.1, Texture 21.6, GLB export 29.4 → ~2 min
  (EM680: 384 s). 973,992 faces, 4096² texture, 28,401 pieces (EM680: 937,746 faces, 4096², 27,785 pieces).
- compare/mewtwo_apose_em680_vs_lianli.png: visually the same model (shape, tail, face, colours).
