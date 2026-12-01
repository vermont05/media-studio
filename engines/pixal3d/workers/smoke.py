import os, sys, time
BASE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("ATTN_BACKEND", "sdpa")
os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
os.environ["FLEX_GEMM_AUTOTUNE_CACHE_PATH"] = os.path.join(BASE, "autotune_cache.json")
sys.path.insert(0, os.path.join(BASE, "Pixal3D"))
import torch
from PIL import Image
import inference as pixal_infer

def _ungate_rembg():
    # pipeline.json requests briaai/RMBG-2.0 (gated). Same BiRefNet architecture: default
    # from_pretrained's rembg to the ungated ZhengPeng7/BiRefNet weights.
    from pixal3d.pipelines import rembg as _rembg
    _orig = _rembg.BiRefNet
    class BiRefNet(_orig):
        def __init__(self, model_name: str = "ZhengPeng7/BiRefNet", **kw):
            super().__init__(model_name="ZhengPeng7/BiRefNet", **kw)  # ignore gated request
    _rembg.BiRefNet = BiRefNet

_ungate_rembg()
t0 = time.time()
pipeline = pixal_infer.init_pipeline(device="cuda", low_vram=True)
pipeline.rembg_model = None  # in.png has alpha; skip rembg entirely
print(f"[smoke] loaded in {time.time()-t0:.1f}s, low_vram={pipeline.low_vram}", flush=True)

img = Image.open("/home/vermont/strata-claude/tasks/pixal3d-ref/in.png")
pre = pipeline.preprocess_image(img)
pre.save("/tmp/smoke_pre.png")
print("[smoke] preprocess ->", pre.size, pre.mode, flush=True)

moge = pixal_infer.load_moge_model(device="cuda")
cam = pixal_infer.get_camera_params_wild_moge("/tmp/smoke_pre.png", moge, device="cuda")
print("[smoke] camera:", cam, flush=True)
moge.cpu(); del moge; torch.cuda.empty_cache()

torch.manual_seed(42)
cond = pipeline.get_proj_cond_ss([pre], camera_angle_x=cam["camera_angle_x"], distance=cam["distance"], mesh_scale=1.0)
coords = pipeline.sample_sparse_structure(cond, 32, 1, {"steps": 12, "guidance_strength": 7.5, "guidance_rescale": 0.7, "rescale_t": 5.0})
print("[smoke] ss occupancy:", tuple(coords.shape), "occupied:", int(coords.sum()), flush=True)
print("[smoke] peak reserved MB:", round(torch.cuda.max_memory_reserved()/2**20, 1), flush=True)
print("[smoke] OK")
