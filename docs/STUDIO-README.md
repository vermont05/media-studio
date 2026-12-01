# Media Studio

One modular studio per box. Python 3 stdlib only — no pip installs, no build step.

## Run

    cp box.example.toml box.toml   # then edit for this machine
    python3 -m studio.server --config box.toml

Open http://localhost:8091. No login: anyone who can reach the port can use the box.
Smoke test: `python3 tests/smoke.py`.

## Job discovery and reusable voices

`GET /api/modules` returns every installed module's actions and request fields under
`modules.<module>.actions.<action>.params`. It includes mode-specific voice choices,
OmniVoice traits and languages, Qwen preset speakers, and music lengths. Submit work to
`POST /api/jobs` with `module`, `action`, and the action's fields.

`POST /api/voices/design` accepts `model: "qwen3"`, `name`, `description`,
`sample_text`, and an optional `seed`. It waits for the normal voice job to finish and
returns `{ "voice": { "id", "name", "kind", "ref_text", "duration" } }`. Use that
`id` as `voice` in later `voice/speak` clone jobs. A request can use `texts` instead
of `text` to speak up to 100 lines in one job. The job's `outputs` list follows the
input order; each WAV asset has `meta.line_index`, `meta.take_index`, and
`meta.duration` in seconds. With multiple takes, outputs are grouped by line.

## What a module is

`modules/<id>/` holds `module.json` (title, icon, needs, models, actions, ui file) and `api.py` with:

- `create(action, body, ctx)` — validate the request, return job params, raise `UserError` for a human message
- `run(job, ctx)` — do the work on the single worker thread, return output files as `[{"kind", "path", ...}]`

`ctx` gives config, db helpers, the job dir, `log(line)`, `progress(stage, fraction)`.
The probe (nvidia-smi/rocm-smi) decides which modules can run here; the rest show as unavailable with the reason.
Heavy ML code runs in runtime venvs (Wan2GP, LTX-2, Hunyuan3D-2), never in this process.
`modules/demo/` is a fake module that proves the plumbing. See `docs/PLAN.md` for the phases (T1 core → T7 installs).
