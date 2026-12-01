"""The scenes job runner: export is core code in studio/scenes.py (ffmpeg), run on the queue worker.

The core Scenes view (web/scenes.js) queues these jobs through POST /api/scenes/<id>/export;
run_job dispatches module "scenes" straight to studio/scenes.py — create() exists only because the
registry checks that every module folder has one.
"""
from studio.errors import UserError


def create(action, body, ctx):
    """Scene jobs are queued by the core scenes routes, never by a module panel."""
    raise UserError("Scene exports are queued by the Scenes view: POST /api/scenes/<id>/export.")


def run(job, ctx):
    """The worker dispatches scenes jobs to studio/scenes.py before it ever reaches here."""
    raise UserError("Scene exports run in core code (studio/scenes.py).")
