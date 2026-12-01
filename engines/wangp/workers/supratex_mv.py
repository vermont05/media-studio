"""Multi-view SUPRA-Tex: project extra pictures (back / left / right) of the object onto the mesh, not just the front.

SUPRA-Tex textures a mesh in two stages: it projects ONE picture onto the surface that picture can see, then a 3D
diffusion model "completes" every surface it didn't see. With only a front picture the back is invented (a backpack
becomes a green jacket). This patch adds more pictures to the projection stage, so completion only fills the gaps.

How a view is projected (no new camera code, SUPRA-Tex's own visibility / projection is reused):
  * the mesh's surface voxels are turned 90/180 degrees about the vertical axis so the view's side faces the
    canonical camera (an exact permutation of the voxel grid),
  * the view's picture is scaled / shifted so its silhouette box matches the turned mesh's silhouette box,
  * observation.visible_cells + observation.project then work exactly as for the front picture,
  * views are merged in priority order (front, back, left, right): a voxel keeps the first view that saw it.

Usage (in the WanGP process, before submitting the task):
    import supratex_mv; supratex_mv.install(); supratex_mv.set_views({"back": img, "left": img, "right": img})
"""

from __future__ import annotations

import numpy as np
import torch
from PIL import Image

# Yaw that turns the given side of the object towards the canonical camera (camera on +z, object front facing +z,
# the object's left side on +x). Left: +x -> +z.
VIEW_ORDER = ("back", "left", "right")
_views: dict[str, Image.Image] = {}
_log = print


def set_views(views: dict[str, Image.Image], log=print):
    global _log
    _views.clear()
    _views.update({k: v for k, v in views.items() if v is not None and k in VIEW_ORDER})
    _log = log


def _turn(coords: torch.Tensor, side: str, n: int) -> torch.Tensor:
    """Voxel coords (N, 3) [x, y, z] of the mesh turned so `side` faces the camera (exact on the grid)."""
    x, y, z = coords[:, 0], coords[:, 1], coords[:, 2]
    if side == "back":
        return torch.stack([n - 1 - x, y, n - 1 - z], 1)
    if side == "left":   # yaw -90: (1,0,0) -> (0,0,1)
        return torch.stack([n - 1 - z, y, x], 1)
    if side == "right":  # yaw +90: (0,0,1) -> (1,0,0)
        return torch.stack([z, y, n - 1 - x], 1)
    raise ValueError(side)


def _unturn(coords: torch.Tensor, side: str, n: int) -> torch.Tensor:
    x, y, z = coords[:, 0], coords[:, 1], coords[:, 2]
    if side == "back":
        return torch.stack([n - 1 - x, y, n - 1 - z], 1)
    if side == "left":   # inverse of (x', z') = (n-1-z, x)
        return torch.stack([z, y, n - 1 - x], 1)
    if side == "right":  # inverse of (x', z') = (z, n-1-x)
        return torch.stack([n - 1 - z, y, x], 1)
    raise ValueError(side)


def _box(mask: np.ndarray):
    ys, xs = np.nonzero(mask)
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


def _align(square: Image.Image, uv: torch.Tensor, size: int = 1024) -> Image.Image:
    """The view's RGBA square resampled so its object box matches the box of the turned mesh's projection (uv in [0,1])."""
    uv = uv.float().cpu().numpy()
    sx0, sy0 = np.percentile(uv, 0.2, axis=0) * size
    sx1, sy1 = np.percentile(uv, 99.8, axis=0) * size
    alpha = np.asarray(square.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS))[..., 3] > 127
    ax0, ay0, ax1, ay1 = _box(alpha)
    # Height decides the scale (characters and most objects are taller than wide; widths differ more between views).
    scale = (sy1 - sy0) / max(1, ay1 - ay0)
    acx, acy, scx, scy = (ax0 + ax1) / 2, (ay0 + ay1) / 2, (sx0 + sx1) / 2, (sy0 + sy1) / 2
    # PIL's AFFINE maps output -> input pixel: in = (out - s_center) / scale + a_center
    a, c = 1 / scale, acx - scx / scale
    e, f = 1 / scale, acy - scy / scale
    big = square.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    return big.transform((size, size), Image.Transform.AFFINE, (a, 0, c, 0, e, f), resample=Image.Resampling.BICUBIC)


def install():
    from models.supratex import observation, supratex_main
    from models.trellis2.sparse import SparseTensor
    from shared.utils.phase_progress import check_abort, set_phase_status

    cls = supratex_main.model_factory
    if getattr(cls, "_mv_installed", False):
        return
    original = cls._observe

    def _observe(self, surface, shape, placement, square, albedo, mra):
        if not _views:
            return original(self, surface, shape, placement, square, albedo, mra)
        set_phase_status("Projecting the Object Image")
        n = observation.RESOLUTION
        coords = surface.coords if hasattr(surface, "coords") else surface
        coords = coords[:, -3:].long()
        fov, dist = placement.camera_angle_x, placement.distance

        # front: exactly what SUPRA-Tex does
        alpha = torch.from_numpy(np.array(square.getchannel("A"), copy=True)).to(self.device)
        stats = {}
        vis = SparseTensor(None, observation.visible_cells(surface, fov, dist, observation.trusted_mask(alpha), stats)).find(surface) >= 0
        uv = observation.project(surface, fov, dist)
        feats = torch.zeros((len(coords), 6), device=uv.device)
        feats[vis] = torch.cat([observation.sample_maps(albedo, uv[vis]), observation.sample_maps(mra, uv[vis])], 1)
        _log(f"[mv] front: {int(vis.sum())} of {len(coords)} surface voxels")

        for side in VIEW_ORDER:
            img = _views.get(side)
            if img is None:
                continue
            set_phase_status(f"Projecting the {side} view")
            turned = _turn(coords, side, n)
            turned_t = turned.to(surface.dtype) if torch.is_tensor(surface) else turned.int()
            uv_k = observation.project(turned_t, fov, dist)
            sq = _align(supratex_main.object_square(img), uv_k)
            _, albedo_k, mra_k = self._materials(sq)
            alpha_k = torch.from_numpy(np.array(sq.getchannel("A"), copy=True)).to(self.device)
            try:
                seen = observation.visible_cells(turned_t, fov, dist, observation.trusted_mask(alpha_k))
            except RuntimeError as e:
                _log(f"[mv] {side}: skipped ({e})")
                continue
            vis_k = SparseTensor(None, _unturn(seen, side, n).to(seen.dtype)).find(surface) >= 0
            new = vis_k & ~vis
            feats[new] = torch.cat([observation.sample_maps(albedo_k, uv_k[new]), observation.sample_maps(mra_k, uv_k[new])], 1)
            vis = vis | vis_k
            _log(f"[mv] {side}: sees {int(vis_k.sum())}, adds {int(new.sum())}; covered {int(vis.sum())} of {len(coords)}")
            check_abort()

        encoded, _ = self.texture_encoder([SparseTensor(feats[vis] * 2 - 1, coords[vis].int())])
        message = observation.observation_message(encoded, coords, vis, shape.coords, self.partial_stats)
        stats.update(admitted=int(vis.sum()), trusted=len(coords))
        check_abort()
        return message, stats

    cls._observe = _observe
    cls._mv_installed = True
