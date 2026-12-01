"""The image module: text→image (Fast / Quality) and image+text→image (Edit), on the Wan2GP runtime.

create() validates the form and keeps everything Reuse needs in params; run() builds a full WanGP
settings dict on top of the runtime's factory defaults (the runner's `defaults` op) and runs it through
the residency manager. count is WanGP's own image batch (batch_size), so N variants come from one run.
"""
from pathlib import Path

from studio import llm
from studio.errors import UserError

SHAPES = {"Square": "1024x1024", "Landscape": "1344x768", "Portrait": "768x1344"}
MODELS = {"z_image_twinflow_turbo": "Fast", "qwen_image_21_turbo_7B": "Quality",
          "qwen_image_edit_plus_20B": "Edit"}
MAX_PROMPT = 4000
ENHANCE_SYS = (
    "You write prompts for a text-to-image model. Rewrite the user's idea as ONE concrete visual "
    "paragraph: the subject and its appearance, the setting, the light, the mood, the framing. Keep "
    "everything the user asked for and add nothing that contradicts it. No lists, no headings, no "
    "style laundry lists. Reply with only the prompt text."
)


def _form(body):
    """The form as the module wants it: validated, with the defaults filled in (this is what Reuse refills)."""
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise UserError("Type a prompt first.")
    if len(prompt) > MAX_PROMPT:
        raise UserError(f"Keep the prompt under {MAX_PROMPT} characters.")
    model = str(body.get("model") or "z_image_twinflow_turbo")
    if model not in MODELS:
        raise UserError(f"Unknown image model '{model}'.")
    shape = str(body.get("shape") or "Square")
    if shape not in SHAPES:
        raise UserError(f"Unknown shape '{shape}'.")
    try:
        count = int(body.get("count") or 1)
    except (TypeError, ValueError):
        raise UserError("The number of variants must be a number.")
    if not 1 <= count <= 4:
        raise UserError("Between 1 and 4 variants per run.")
    try:
        seed = int(body.get("seed") if body.get("seed") not in (None, "") else -1)
    except (TypeError, ValueError):
        raise UserError("The seed must be a whole number (-1 picks a random one).")
    return {"prompt": prompt, "model": model, "shape": shape, "count": count,
            "seed": seed, "enhance": bool(body.get("enhance"))}


def create(action, body, ctx):
    """generate needs a prompt; edit needs a prompt plus exactly one image from the library."""
    if action not in ("generate", "edit"):
        raise UserError(f"image has no action {action}.")
    form = _form(body)
    form["action"] = action
    inputs = list(body.get("inputs") or [])
    if action == "edit" and not inputs:
        mentioned = [str(item) for item in (body.get("ingredients") or [])
                     if (ctx.db.get_asset(str(item)) or {}).get("kind") == "image"]
        if mentioned:
            inputs = [mentioned[0]]  # an @mentioned picture is the picture to edit, when none was picked
    if action == "edit":
        if len(inputs) != 1:
            raise UserError("Edit takes exactly one image from the library.")
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or asset["kind"] != "image":
            raise UserError("Edit needs an image asset.")
        if form["model"] == "z_image_twinflow_turbo":
            form["model"] = "qwen_image_edit_plus_20B"  # the Fast model cannot take an image
    form["inputs"] = inputs
    return form


def _enhance(prompt, ctx):
    """The LLM's rewrite of the prompt, or the original with a note when the model can't answer."""
    try:
        text = "".join(llm.chat_stream([{"role": "user", "content": f"Idea: {prompt}"}], ENHANCE_SYS)).strip()
        text = text.strip('"').strip()
        if len(text) < 20:
            raise UserError("the enhancer answered nothing useful")
        ctx.log(f"enhanced prompt: {text[:160]}")
        return text, ""
    except UserError as error:
        ctx.log(f"enhance skipped: {error}")
        return prompt, f"enhance skipped: {error}"
    except Exception as error:
        ctx.log(f"enhance skipped: {error}")
        return prompt, f"enhance skipped: {type(error).__name__}: {error}"


def _report(ctx, stage, fraction):
    """Route the runner's progress: residency's load lines belong to "Load model" (jobs.py maps
    "loading:"/"warm" there), the model's own lines to the "Generate" step."""
    stage = str(stage)
    if stage == "warm" or stage.startswith("loading:"):
        ctx.progress(stage, fraction)
    elif ctx.step is not None:
        ctx.step("Generate", stage, fraction)
    else:
        ctx.progress(stage, fraction)


def run(job, ctx):
    """One WanGP image task: the factory defaults, this form on top, and one asset per returned file."""
    params = dict(job.get("params") or {})
    if ctx.residency is None:
        raise UserError("The residency manager isn't running.")
    action = str(params.get("action") or "generate")
    model = str(params.get("model") or "z_image_twinflow_turbo")
    note = ""
    prompt = str(params.get("prompt") or "")
    if params.get("enhance"):
        prompt, note = _enhance(prompt, ctx)

    settings = dict(ctx.residency.defaults(model, ctx.progress))  # the runtime's factory settings are the base
    settings.update({
        "model_type": model,
        "prompt": prompt,
        "image_mode": 1,                 # these models answer with a still image
        "resolution": SHAPES.get(params.get("shape") or "Square", "1024x1024"),
        "batch_size": int(params.get("count") or 1),
        "seed": int(params.get("seed") if params.get("seed") is not None else -1),
    })
    if action == "edit":
        inputs = list(params.get("inputs") or [])
        asset = ctx.db.get_asset(inputs[0]) if inputs else None
        if asset is None or not Path(str(asset["path"])).is_file():
            raise UserError("The image to edit is no longer in the library.")
        settings["image_guide"] = str(asset["path"])

    ctx.log(f"running {model} ({action}, {settings['resolution']}, batch {settings['batch_size']})")
    files = ctx.residency.run(model, settings, ctx.job_dir, lambda stage, fraction: _report(ctx, stage, fraction))
    if not files:
        raise UserError("The runner produced no image.")

    reuse = {key: params.get(key) for key in ("action", "prompt", "model", "shape", "count", "seed", "enhance")}
    reuse["inputs"] = list(params.get("inputs") or [])
    outputs = []
    for path in files:
        outputs.append({
            "kind": "image", "path": str(path), "prompt": prompt, "params": dict(reuse),
            "meta": {"model": model, "label": MODELS.get(model, model), "action": action,
                     "resolution": settings["resolution"], "seed": settings["seed"],
                     "enhanced": prompt != params.get("prompt"), "note": note},
        })
    if ctx.step is not None:
        ctx.step("Save")
    return outputs
