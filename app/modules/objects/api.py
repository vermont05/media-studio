"""The objects module: one photo, or a set of views of one object, becomes a .glb mesh.

The steps are engines/wangp/workers/obj3d_worker.py and engines/hunyuan3d/workers/mv_shape_worker.py, run from the Wan2GP and
Hunyuan3D-2 venvs — the same commands LTX Studio's make3d()/make3d_mv() and the turnaround app's
media.py build. Each step is a one-shot job: the residency manager frees the GPU for it (studio/oneshot.py).
"""
import shutil
from pathlib import Path

from studio import oneshot
from studio.errors import UserError

OBJ3D_WORKER, MV_SHAPE_WORKER = "obj3d_worker.py", "mv_shape_worker.py"
ENGINES3D = ("hunyuan", "trellis")  # the obj3d_worker --engine values
TEXTURES3D = {"supratex": "supratex", "default": "default", "none": None}  # texture choice -> --texturer (None = --no-texture)
OWN_PAINTER = {"hunyuan": "Hunyuan3D Paint", "trellis": "TRELLIS texture"}  # each engine's own texture painter
MV_SIDES = ("front", "left", "back", "right")  # a views job's sides, in the workers' flag names
MAX_NAME = 60
TIMEOUT = 3600


def _engine_workers(ctx, engine, script):
    """engines/<engine>/workers, checked to hold the script this step runs."""
    workers = Path(str(((ctx.config.get("engines") or {}).get(engine) or {}).get("workers") or "")).expanduser()
    if not (workers / script).is_file():
        raise UserError(f"{script} isn't in {workers}. Run ./install.sh to set up the {engine} engine.")
    return workers


def workers_dir(ctx):
    """engines/wangp/workers: obj3d_worker.py (shape + texture through WanGP). Also the steps' working directory."""
    return _engine_workers(ctx, "wangp", OBJ3D_WORKER)


def hy_workers_dir(ctx):
    """engines/hunyuan3d/workers: mv_shape_worker.py (Hunyuan3D-2mv multi-view shape)."""
    return _engine_workers(ctx, "hunyuan3d", MV_SHAPE_WORKER)


def venvs(ctx):
    """The two interpreters the workers need: Wan2GP for shape+texture, Hunyuan3D-2 for the multi-view shape."""
    runtimes = ctx.config.get("runtimes") or {}
    wan = (runtimes.get("wangp") or {}).get("python")
    hy = (runtimes.get("hunyuan3d") or {}).get("python")
    if not wan:
        raise UserError("The wangp engine isn't installed on this box (./install.sh).")
    if not hy:
        raise UserError("The hunyuan3d engine isn't installed on this box (./install.sh).")
    return wan, hy


def _image_input(ctx, asset_id, what):
    """A library picture, checked to be a picture that's still on disk."""
    asset = ctx.db.get_asset(str(asset_id))
    if asset is None or asset["kind"] != "image":
        raise UserError(f"The {what} isn't an image asset in the library.")
    if not Path(str(asset["path"])).is_file():
        raise UserError(f"The {what} is no longer on this box.")
    return asset


def create(action, body, ctx):
    """from_image needs one photo (an engine and a texture choice); from_views needs Front plus one more side;
    retexture repaints an existing mesh (one mesh + one picture — the SUPRA-Tex paint source)."""
    name = str(body.get("name") or "").strip()[:MAX_NAME]
    if action == "retexture":
        inputs = list(body.get("inputs") or [])
        if len(inputs) != 2:
            raise UserError("Retexture takes exactly two inputs: the mesh, and one picture to paint from.")
        mesh = ctx.db.get_asset(inputs[0])
        if mesh is None or mesh["kind"] != "mesh":
            raise UserError("Retexture needs a mesh asset as its first input.")
        if not Path(str(mesh["path"])).is_file():
            raise UserError("The mesh is no longer on this box.")
        _image_input(ctx, inputs[1], "paint picture")
        return {"mode": "retexture", "texture": True, "name": name, "inputs": inputs,
                "painter": "SUPRA-Tex"}
    if action == "from_image":
        inputs = list(body.get("inputs") or [])
        if len(inputs) != 1:
            raise UserError("One photo mode takes exactly one image from the library.")
        _image_input(ctx, inputs[0], "photo")
        engine = str(body.get("engine") or "hunyuan")
        if engine not in ENGINES3D:
            raise UserError("That 3D method isn't known.")
        texture = str(body.get("texture") or "supratex")
        if texture not in TEXTURES3D:
            raise UserError("That texture option isn't known.")
        return {"mode": "photo", "engine": engine, "texture": texture, "name": name, "inputs": inputs,
                "painter": OWN_PAINTER[engine] if texture == "default" else ("SUPRA-Tex" if texture == "supratex" else None)}
    if action == "from_views":
        views = {}
        for side in MV_SIDES:
            value = str((body.get("views") or {}).get(side) or "")
            if value:
                _image_input(ctx, value, f"{side} view")
                views[side] = value
        if "front" not in views:
            raise UserError("Add at least the Front view (plus one or more of Left / Back / Right).")
        if len(views) < 2:
            raise UserError("Add at least one more view (Left, Back or Right). With only one picture, use One photo mode.")
        return {"mode": "views", "views": [side for side in MV_SIDES if side in views],
                "texture": bool(body.get("texture", True)), "fast": bool(body.get("fast")),
                "name": name, "inputs": [views[side] for side in MV_SIDES if side in views]}
    raise UserError(f"objects has no action {action}.")


def object_commands(ctx, job_dir, params):
    """The steps that build model.glb, same commands as LTX Studio's make3d() / make3d_mv() (media.py's object_commands).
    Each step is (key, title, label, command, output file); shape and cutouts stay in the job's work/ subfolder."""
    workers = workers_dir(ctx)
    wan_python, hy_python = venvs(ctx)
    out = job_dir / "model.glb"
    name = str(params.get("name") or "object")
    if params.get("mode") == "retexture":  # obj3d_worker paints an existing --mesh (media.py's views path does the same)
        cmd = [wan_python, str(workers / OBJ3D_WORKER), "--mesh", str(job_dir / "input.glb"),
               "--image", str(job_dir / "input.png"), "--out", str(out), "--name", name]
        return [("texture", "Painting the mesh from the picture (SUPRA-Tex)", "supratex", cmd, out)]
    if params.get("mode") != "views":
        texturer = TEXTURES3D.get(str(params.get("texture", "supratex")), "supratex")
        cmd = [wan_python, str(workers / OBJ3D_WORKER), "--image", str(job_dir / "input.png"), "--out", str(out),
               "--engine", str(params.get("engine", "hunyuan")), "--name", name]
        if texturer is None:
            cmd.append("--no-texture")
        elif texturer != "default":
            cmd += ["--texturer", texturer]
        engine = str(params.get("engine", "hunyuan"))
        label = f"obj3d-{engine}"
        return [("model", "Building the 3D model", label, cmd, out)]
    work, cut = job_dir / "work", job_dir / "work" / "cutouts"
    shape = work / "shape.glb"
    sides = [side for side in MV_SIDES if side in (params.get("views") or [])]
    shape_cmd = [hy_python, str(hy_workers_dir(ctx) / MV_SHAPE_WORKER), "--out", str(shape), "--save-cutouts", str(cut)]
    for side in sides:
        shape_cmd += [f"--{side}", str(job_dir / f"{side}.png")]
    if params.get("fast"):
        shape_cmd.append("--fast")
    steps = [("shape", f"Building the shape from {', '.join(sides)} (Hunyuan3D-2mv)", "mv-shape", shape_cmd, shape)]
    if params.get("texture"):
        tex_cmd = [wan_python, str(workers / OBJ3D_WORKER), "--mesh", str(shape), "--image", str(cut / "front.png"),
                   "--out", str(out), "--name", name]
        for side in ("left", "back", "right"):  # SUPRA-Tex projects each side that was drawn
            if side in sides:
                tex_cmd += [f"--{side}", str(cut / f"{side}.png")]
        steps.append(("texture", "Painting it from every view (SUPRA-Tex)", "supratex", tex_cmd, out))
    return steps


def run(job, ctx):
    """One 3D-object job: the steps object_commands() builds, run in order, writing model.glb.
    A views job keeps its shape and cutouts in work/; without a texture the bare shape is the result."""
    params = dict(job.get("params") or {})
    if ctx.step is not None:
        ctx.step("load")
    job_dir = Path(ctx.job_dir)
    out = job_dir / "model.glb"
    if params.get("mode") == "retexture":
        mesh = ctx.db.get_asset((params.get("inputs") or [""])[0])
        picture = ctx.db.get_asset((params.get("inputs") + [""])[1])
        if mesh is None or not Path(str(mesh["path"])).is_file():
            raise UserError("The mesh this job was made from is gone. Pick it again.")
        if picture is None or not Path(str(picture["path"])).is_file():
            raise UserError("The paint picture this job was made from is gone. Pick it again.")
        shutil.copyfile(str(mesh["path"]), job_dir / "input.glb")
        shutil.copyfile(str(picture["path"]), job_dir / "input.png")
    elif params.get("mode") == "views":
        sources = [(side, ctx.db.get_asset(asset_id)) for side, asset_id in
                   [(side, (params.get("views") or {}).get(side)) for side in (params.get("views") or [])]]
        for side, asset in sources:
            if asset is None:
                raise UserError(f"The {side} view this job was made from is gone. Pick it again.")
            shutil.copyfile(str(asset["path"]), job_dir / f"{side}.png")
        (job_dir / "work").mkdir(exist_ok=True)
    else:
        asset = ctx.db.get_asset((params.get("inputs") or [""])[0])
        if asset is None or not Path(str(asset["path"])).is_file():
            raise UserError("The picture this job was made from is gone. Pick it again.")
        shutil.copyfile(str(asset["path"]), job_dir / "input.png")

    steps = object_commands(ctx, job_dir, params)
    for key, title, label, command, result in steps:
        if ctx.step is not None:
            ctx.step("texture" if key == "texture" else "shape")
        ctx.progress(title, 0.0)
        oneshot.run(ctx, label, command, oneshot.MarkerStages("3d"), cwd=workers_dir(ctx), timeout=TIMEOUT)
        if not Path(result).is_file():
            raise UserError(oneshot.last_error_line(oneshot.tail_of(ctx)) or f"{title} produced no file.")
        if key == "shape" and not params.get("texture"):
            shutil.copyfile(result, out)  # the bare shape is the result, as LTX Studio copies it
    if not out.is_file():
        raise UserError("The 3D steps finished without a model.glb.")
    if ctx.step is not None:
        ctx.step("export")

    reuse = {"action": str(params.get("mode") or "photo"), "name": params.get("name"),
             "engine": params.get("engine"), "texture": params.get("texture"),
             "fast": params.get("fast"), "views": params.get("views"),
             "inputs": list(params.get("inputs") or [])}
    return [{"kind": "mesh", "path": str(out),
             "prompt": str(params.get("name") or "").strip(), "params": dict(reuse),
             "meta": {"model": "hunyuan3d", "label": str(params.get("name") or "object"),
                      "mode": params.get("mode"), "engine": params.get("engine"),
                      "texture": params.get("texture"), "painter": params.get("painter")}}]
