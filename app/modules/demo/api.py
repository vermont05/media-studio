"""The demo module: proves the plumbing (queue, ctx, residency, progress, steps, outputs, parents) with no GPU work.

create() checks the request; run() goes through ctx.residency.run, so the model loads on intent/job
exactly like a real runtime and the fake runner writes the output file. make_text_ask adds the review
gate: the job pauses as "waiting" for an approve/redo (with four generated test tiles as the review
images, so the review dialog has real pictures), and a queue continuation finishes it.
"""
import struct
import time
import zlib
from pathlib import Path

from studio import jobs
from studio.errors import UserError

MAX_TEXT = 2000
MODEL = "demo-model"
TILES = (("front", (47, 85, 151)), ("left", (44, 122, 75)), ("back", (154, 92, 44)), ("right", (110, 52, 122)))


def create(action, body, ctx):
    """make_text and make_text_ask (the same text; ask pauses the job for a review after the fake work)."""
    if action not in ("make_text", "make_text_ask"):
        raise UserError(f"demo has no action {action}.")
    text = str(body.get("text") or "").strip()
    if not text:
        raise UserError("Type some text first.")
    if len(text) > MAX_TEXT:
        raise UserError(f"Keep the text under {MAX_TEXT} characters.")
    return {"action": action, "prompt": text, "inputs": list(body.get("inputs") or [])}


def _png_chunk(tag, data):
    """One PNG chunk (length, tag, data, CRC) — enough for a solid-color test tile."""
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def review_tiles(ctx):
    """Four solid-color 640x480 PNGs (front/left/back/right): the review dialog's test images,
    built with struct+zlib so the demo needs no imaging library."""
    width, height = 640, 480
    outputs = []
    for name, rgb in TILES:
        target = Path(ctx.job_dir) / f"tile-{name}.png"
        raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
        png = (b"\x89PNG\r\n\x1a\n"
               + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
               + _png_chunk(b"IDAT", zlib.compress(raw, 6))
               + _png_chunk(b"IEND", b""))
        target.write_bytes(png)
        outputs.append({"kind": "image", "path": str(target), "prompt": f"test tile: {name}",
                        "params": {"source": "demo review"}, "tags": ["pose review"],
                        "meta": {"label": name}})
    return outputs


def _report(ctx, stage, fraction):
    """Route the runner's progress: residency's load lines belong to the "Load model" step (jobs.py
    maps "loading:"/"warm" there), everything else is the "Generate" step."""
    stage = str(stage)
    if stage == "warm" or stage.startswith("loading:"):
        ctx.progress(stage, fraction)
    else:
        ctx.step("Generate", stage, fraction)


def run(job, ctx):
    """Run through the residency manager (which loads the model first) and register the file it wrote.
    make_text_ask then pauses the job for the user with its four test tiles; the stored continuation
    finishes it once reviewed."""
    params = job.get("params") or {}
    if ctx.residency is None:
        raise UserError("The residency manager isn't running.")
    ctx.log(f"running {MODEL}...")
    files = ctx.residency.run(MODEL, {"prompt": params.get("prompt", "")}, ctx.job_dir,
                              lambda stage, fraction: _report(ctx, stage, fraction))
    if not files:
        raise UserError("The runner produced no file.")
    out = Path(files[0])
    ctx.log(f"wrote {out.name}")
    ctx.step("Save")
    if str(params.get("action")) == "make_text_ask" and not params.get("reviewed"):
        ctx.step("Review")
        registered = jobs.register_outputs(ctx.config, job, review_tiles(ctx),
                                           first_index=len(job.get("outputs") or []))
        review = {"title": f"Approve this text: {params.get('prompt', '')[:40]}",
                  "images": [item["id"] for item in registered],
                  "actions": ["approve", "redo"]}
        jobs.request_review(ctx.config, job["id"], review,
                            {"action": "make_text_done", "params": {**params, "reviewed": True,
                                                                    "asked_at": time.time()}})
        raise jobs.ReviewPaused(review)
    return [{"kind": "text", "path": str(out), "prompt": params.get("prompt", "")}]
