#!/usr/bin/env python
"""Native Pixal3D (TencentARC/Pixal3D, official shape + texture) runner for lianli.

Self-contained: uses ./Pixal3D (official code) + weights from Hugging Face TencentARC/Pixal3D.
Prints one JSON line per stage (EM680 Mesh Studio stage names) and the output GLB.

Usage: run.py IMAGE.png OUT.glb [--seed 42] [--steps 12] [--texture-size 4096]
          [--faces 1000000] [--no-texture] [--resolution 1024] [--standard-vram]
"""
import os
import sys
import json
import time
import argparse

BASE = os.path.dirname(os.path.abspath(__file__))
# AMD (a ROCm torch): nvdiffrast and NATTEN don't build for ROCm, so engines/pixal3d/rocm/shims stands in for them
# (pure torch), attention runs on SDPA (sparse too) with AOTriton's memory-efficient kernels. Read from the installed
# torch's version without importing it, so the settings are in place before torch starts.
try:
    import importlib.metadata as _metadata
    ROCM = "rocm" in _metadata.version("torch")
except Exception:
    ROCM = False
if ROCM:
    sys.path.insert(0, os.path.join(os.path.dirname(BASE), "rocm", "shims"))
    os.environ.setdefault("SPARSE_ATTN_BACKEND", "sdpa")
    os.environ.setdefault("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", "1")
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:False")   # em680's measured setting
os.environ.setdefault("ATTN_BACKEND", "sdpa")
os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
os.environ["FLEX_GEMM_AUTOTUNE_CACHE_PATH"] = os.path.join(os.path.dirname(BASE), "autotune_cache.json")
os.environ["FLEX_GEMM_AUTOTUNER_VERBOSE"] = "0"
sys.path.insert(0, os.path.join(os.path.dirname(BASE), "upstream"))

import numpy as np
import torch
from PIL import Image


def emit(stage, seconds=None, **extra):
    rec = {"stage": stage}
    if seconds is not None:
        rec["seconds"] = round(seconds, 1)
    rec.update(extra)
    print(json.dumps(rec), flush=True)


class StageTimer:
    def __init__(self):
        self.t = None

    def __call__(self, name, start=True):
        if start:
            torch.cuda.synchronize()
            self.t = time.time()
        return name

    def end(self, name):
        torch.cuda.synchronize()
        emit(name, time.time() - self.t)


def peak_vram_mb():
    alloc = torch.cuda.max_memory_allocated() / 2**20
    reserved = torch.cuda.max_memory_reserved() / 2**20
    return round(max(reserved, alloc), 1)




class _Spec:
    """A model pipeline.json names, not loaded yet (Pipeline.__init__ calls eval() on every value)."""
    def __init__(self, paths): self.paths = paths
    def eval(self): return self


class LazyModels(dict):
    """pipeline.models that loads a model the first time a stage asks for it. The official loader reads all four 5 GB
    flow models into RAM up front (~25 GB with the image encoders): the OOM killer took two runs on this 29 GB box."""
    def __getitem__(self, key):
        value = dict.__getitem__(self, key)
        if isinstance(value, _Spec):
            from pixal3d import models as _models
            t = time.time()
            for i, path in enumerate(value.paths):
                try:
                    value = _ORIG_FROM_PRETRAINED(path)
                    break
                except Exception:
                    if i == len(value.paths) - 1:
                        raise
            value.eval()
            dict.__setitem__(self, key, value)
            emit("Loaded", model=key, seconds=round(time.time() - t, 1), ram_mb=rss_mb())
        return value


_ORIG_FROM_PRETRAINED = None


def install_lazy_loading():
    """pipeline.json's models become _Specs ("TencentARC/Pixal3D/ckpts/<name>", the form the loader tries first and
    that resolves through the HF cache); LazyModels loads each on first use."""
    global _ORIG_FROM_PRETRAINED
    from pixal3d import models as _models
    from pixal3d.pipelines import base as _base
    _ORIG_FROM_PRETRAINED = _models.from_pretrained
    _models.from_pretrained = lambda path, *a, **k: _Spec([path])
    orig_init = _base.Pipeline.__init__
    def init(self, models=None):
        orig_init(self, None if models is None else LazyModels(models))
    _base.Pipeline.__init__ = init


def drop(pipeline, *names):
    """Free a finished stage's models (flow model and its image encoder) from GPU and RAM."""
    import gc
    for name in names:
        if name.startswith("image_cond_model"):
            setattr(pipeline, name, None)
        else:
            pipeline.models.pop(name, None)
    gc.collect()
    torch.cuda.empty_cache()
    emit("Dropped", models=list(names), ram_mb=rss_mb())


def release(pipeline, keep=()):
    """Drop every model not named in keep, from the GPU and from RAM. In low_vram mode the pipeline parks all its
    models in system RAM (23.6 GB peak on a 29 GB box: the OOM killer took the run at the decode step)."""
    import gc
    for name in list(pipeline.models):
        if not any(k in name for k in keep):
            pipeline.models.pop(name, None)
    for attr in [a for a in vars(pipeline) if a.startswith("image_cond_model") or a == "rembg_model"]:
        setattr(pipeline, attr, None)
    gc.collect()
    torch.cuda.empty_cache()
    emit("Released", ram_mb=rss_mb(), models=sorted(pipeline.models))


def rss_mb():
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    return None



def naf_lowres():
    """Cards under 12 GB (jonsbo's 5060, em680's 7600M XT): NAF's attention upsamples its key/value maps to full
    resolution first, a single 4 GB allocation at 1024. Instead: patch NAF's torch-hub copy to call na2d_lowres
    (engines/pixal3d/patches/naf-lowres.patch, idempotent), and give the natten module that function from the pure-
    torch stand-in if the real natten lacks it. Runs before the pipeline imports NAF."""
    import subprocess
    if not ROCM and torch.cuda.get_device_properties(0).total_memory >= 12 * 2**30:
        return
    engine = os.path.dirname(BASE)
    hub = os.path.join(torch.hub.get_dir(), "valeoai_NAF_main")
    if not os.path.isdir(hub):
        torch.hub.list("valeoai/NAF", trust_repo=True)   # fetches the repo into the hub cache, as the pipeline would
    target = os.path.join(hub, "src", "layers", "attentions.py")
    if os.path.isfile(target) and "NATTEN_LOWRES" not in open(target).read():
        subprocess.run(["git", "apply", "-p1", os.path.join(engine, "patches", "naf-lowres.patch")], cwd=hub, check=True)
        emit("NAF low-res attention patched", path=hub)
    import natten
    if not hasattr(natten, "na2d_lowres"):
        import importlib.util
        spec = importlib.util.spec_from_file_location("natten_lowres_shim", os.path.join(engine, "rocm", "shims", "natten", "__init__.py"))
        shim = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(shim)
        # the stand-in returns bf16 (what em680's all-shim path expects); next to the real natten the features stay in
        # the query's dtype, or grid_sample later fails with "expected scalar type BFloat16 but found Float"
        natten.na2d_lowres = lambda q, k, v, kernel_size, **kw: shim.na2d_lowres(q, k, v, kernel_size, **{"out_dtype": q.dtype, **kw})

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("output")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--steps", type=int, default=12, help="sampling steps for ss/shape/tex")
    ap.add_argument("--texture-size", type=int, default=4096)
    ap.add_argument("--faces", type=int, default=1_000_000, help="decimation_target")
    ap.add_argument("--no-texture", action="store_true")
    ap.add_argument("--resolution", type=int, default=1024, help="1024 (EM680's) or 1536")
    ap.add_argument("--standard-vram", action="store_true",
                    help="keep all models on GPU (needs ~18GB; default low_vram fits 16GB)")
    args = ap.parse_args()

    low_vram = not args.standard_vram
    st = StageTimer()

    # ---- Loading models ----
    st("Loading models")
    import inference as pixal_infer  # official inference.py from ./Pixal3D
    # pipeline.json requests briaai/RMBG-2.0 (gated on HF). Same BiRefNet architecture:
    # default rembg construction to the ungated ZhengPeng7/BiRefNet weights.
    from pixal3d.pipelines import rembg as _rembg
    _orig_rembg = _rembg.BiRefNet
    class BiRefNet(_orig_rembg):
        def __init__(self, model_name: str = "ZhengPeng7/BiRefNet", **kw):
            super().__init__(model_name="ZhengPeng7/BiRefNet", **kw)  # ignore gated request
    _rembg.BiRefNet = BiRefNet
    install_lazy_loading()
    naf_lowres()
    # PIXAL3D_MODEL_PATH: a local copy of TencentARC/Pixal3D (em680: ~/models/pixal3d); else the Hugging Face id.
    model_path = os.environ.get("PIXAL3D_MODEL_PATH")
    pipeline = (pixal_infer.init_pipeline(model_path=model_path, device="cuda", low_vram=low_vram) if model_path
                else pixal_infer.init_pipeline(device="cuda", low_vram=low_vram))
    img = Image.open(args.image)
    has_alpha = img.mode == "RGBA" and not np.all(np.array(img)[:, :, 3] == 255)
    if has_alpha:
        pipeline.rembg_model = None  # alpha present: preprocess_image never touches rembg
    st.end("Loading models")

    # ---- Preprocess (cutout if no alpha) + camera estimation (MoGe-2) ----
    # EM680 lists no stage for these; folded into "Sparse structure" seconds.
    st("Sparse structure")
    img = Image.open(args.image)
    image_preprocessed = pipeline.preprocess_image(img)

    tmp_path = os.path.join(os.path.dirname(os.path.abspath(args.output)),
                            f"_tmp_preprocessed_{int(time.time()*1000)}.png")
    image_preprocessed.save(tmp_path)
    print("[MoGe-2] Estimating camera...", flush=True)
    moge_model = pixal_infer.load_moge_model(device="cuda")
    camera_params = pixal_infer.get_camera_params_wild_moge(
        tmp_path, moge_model, device="cuda", mesh_scale=1.0, extend_pixel=0, image_resolution=512)
    print(f"  camera_angle_x={camera_params['camera_angle_x']:.4f}, distance={camera_params['distance']:.4f}", flush=True)
    moge_model.cpu()
    del moge_model
    torch.cuda.empty_cache()
    os.remove(tmp_path)

    # ---- Stages via pipeline internals (EM680 stage names) ----
    torch.manual_seed(args.seed)
    steps = args.steps
    ss_params = {"steps": steps, "guidance_strength": 7.5, "guidance_rescale": 0.7, "rescale_t": 5.0}
    shape_params = {"steps": steps, "guidance_strength": 7.5, "guidance_rescale": 0.5, "rescale_t": 3.0}
    tex_params = {"steps": steps, "guidance_strength": 1.0, "guidance_rescale": 0.0, "rescale_t": 3.0}
    camera_angle_x, distance, mesh_scale = camera_params["camera_angle_x"], camera_params["distance"], camera_params.get("mesh_scale", 1.0)
    image = image_preprocessed

    pipeline_type = f"{args.resolution}_cascade"
    hr_resolution = args.resolution
    max_num_tokens = 49152

    # Stage: Sparse structure
    cond_ss = pipeline.get_proj_cond_ss([image], camera_angle_x=camera_angle_x, distance=distance, mesh_scale=mesh_scale)
    coords = pipeline.sample_sparse_structure(cond_ss, 32, 1, ss_params)
    del cond_ss
    drop(pipeline, "sparse_structure_flow_model", "sparse_structure_decoder", "image_cond_model_ss")
    st.end("Sparse structure")

    # Stage: Shape 512
    st("Shape 512")
    cond_lr = pipeline.get_proj_cond_shape(pipeline.image_cond_model_shape_512, [image], coords,
                                           camera_angle_x=camera_angle_x, distance=distance, mesh_scale=mesh_scale)
    lr_slat = pipeline.sample_shape_slat(cond_lr, pipeline.models["shape_slat_flow_model_512"], coords, shape_params)
    del cond_lr
    drop(pipeline, "shape_slat_flow_model_512", "image_cond_model_shape_512")
    st.end("Shape 512")

    # Stage: Shape 1024 (upsample + HR sampling)
    st("Shape 1024")
    if pipeline.low_vram:
        pipeline.models["shape_slat_decoder"].to(pipeline.device)
        pipeline.models["shape_slat_decoder"].low_vram = True
    hr_coords = pipeline.models["shape_slat_decoder"].upsample(lr_slat, upsample_times=4)
    if pipeline.low_vram:
        pipeline.models["shape_slat_decoder"].cpu()
        pipeline.models["shape_slat_decoder"].low_vram = False
    lr_resolution = 512
    actual_hr = hr_resolution
    while True:
        grid_res = actual_hr // 16
        quant = torch.cat([hr_coords[:, :1],
                           ((hr_coords[:, 1:] + 0.5) / lr_resolution * (grid_res - 1)).round().int()], dim=1)
        hr_coords_unique = quant.unique(dim=0)
        if hr_coords_unique.shape[0] < max_num_tokens or actual_hr == 1024:
            break
        actual_hr -= 128
    del lr_slat, hr_coords, quant
    torch.cuda.empty_cache()
    cond_hr = pipeline.get_proj_cond_shape(pipeline.image_cond_model_shape_1024, [image], hr_coords_unique,
                                           camera_angle_x=camera_angle_x, distance=distance, mesh_scale=mesh_scale,
                                           grid_resolution_override=actual_hr // 16)
    flow_hr = pipeline.models["shape_slat_flow_model_1024"]
    from pixal3d.modules.sparse import SparseTensor
    noise_hr = SparseTensor(feats=torch.randn(hr_coords_unique.shape[0], flow_hr.in_channels).to(pipeline.device),
                            coords=hr_coords_unique)
    sampler_params_hr = {**pipeline.shape_slat_sampler_params, **shape_params}
    if pipeline.low_vram:
        flow_hr.to(pipeline.device)
    hr_slat = pipeline.shape_slat_sampler.sample(
        flow_hr, noise_hr, **cond_hr, **sampler_params_hr, verbose=True,
        tqdm_desc=f"Sampling HR shape SLat (proj, {actual_hr})").samples
    if pipeline.low_vram:
        flow_hr.cpu()
    std = torch.tensor(pipeline.shape_slat_normalization["std"])[None].to(hr_slat.device)
    mean = torch.tensor(pipeline.shape_slat_normalization["mean"])[None].to(hr_slat.device)
    shape_slat = hr_slat * std + mean
    del cond_hr, noise_hr, hr_slat, hr_coords_unique, flow_hr
    drop(pipeline, "shape_slat_flow_model_1024", "image_cond_model_shape_1024")
    st.end("Shape 1024")

    # Stage: Texture (+ decode)
    st("Texture")
    if not args.no_texture:
        cond_tex = pipeline.get_proj_cond_shape(pipeline.image_cond_model_tex_1024, [image], shape_slat.coords,
                                                camera_angle_x=camera_angle_x, distance=distance, mesh_scale=mesh_scale,
                                                grid_resolution_override=actual_hr // 16)
        tex_slat = pipeline.sample_tex_slat(cond_tex, pipeline.models["tex_slat_flow_model_1024"], shape_slat, tex_params)
        del cond_tex
        release(pipeline, keep=("decoder",))
        mesh = pipeline.decode_latent(shape_slat, tex_slat, actual_hr)[0]   # a list, one mesh per image
    else:
        release(pipeline, keep=("decoder",))
        mesh_list, _ = pipeline.decode_shape_slat(shape_slat, actual_hr)
        mesh = None  # handled below
    st.end("Texture")
    del shape_slat
    if not args.no_texture:
        del tex_slat
    release(pipeline, keep=())   # the export needs only the decoded mesh

    # ---- GLB export ----
    st("GLB export")
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    rot = np.array([
        [-1, 0, 0, 0],
        [0, 0, -1, 0],
        [0, -1, 0, 0],
        [0, 0, 0, 1],
    ], dtype=np.float64)
    if not args.no_texture:
        import o_voxel
        glb = o_voxel.postprocess.to_glb(
            # on the GPU, as Pixal3D's inference.py passes them: in low-VRAM mode the decoder leaves them in RAM,
            # and CuMesh's remesh then mixes devices (em680: "cuda:0 and cpu")
            vertices=mesh.vertices, faces=mesh.faces, attr_volume=mesh.attrs.cuda(),
            coords=mesh.coords.cuda(), attr_layout=pipeline.pbr_attr_layout,
            grid_size=actual_hr, aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
            decimation_target=args.faces, texture_size=args.texture_size,
            remesh=True, remesh_band=1, remesh_project=0, use_tqdm=True)
        glb.apply_transform(rot)
        glb.export(args.output, extension_webp=True)
    else:
        import trimesh
        m = mesh_list[0]
        glb = trimesh.Trimesh(vertices=m.vertices.detach().cpu().numpy(),
                              faces=m.faces.detach().cpu().numpy(), process=False)
        glb.apply_transform(rot)
        glb.export(args.output)
    st.end("GLB export")

    emit("Peak VRAM", mb=peak_vram_mb())
    print(f"[Done] GLB saved to: {args.output}", flush=True)


if __name__ == "__main__":
    main()
