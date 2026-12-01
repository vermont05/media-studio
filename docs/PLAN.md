# Media Studio: plan

One modular studio installed on every box. Each box enables the modules its hardware can run.
It replaces EM680's iframe hub (:8090) and grows out of lianli's Turnaround "Media Studio".

| Box | GPU | Backend | Port |
|---|---|---|---|
| lianli | RTX 5060 Ti 16 GB | CUDA | 8090 (after cut-over; dev on 8091) |
| jonsbo | RTX 5060 8 GB | CUDA | 8090 |
| em680 | AMD 8 GB eGPU | ROCm | 8090 (replaces the hub) |

## Principles
1. **Work first, models second.** You can open any tab and start typing right away. A tab never waits on a model.
   Models load only when there's a real sign you want them: you focus or type in a prompt, or you submit a job.
   Unloading can happen any time; it's cheap.
2. **Measure every load and unload.** Each move between disk, RAM and VRAM is timed and saved. A Models panel shows
   what's cheap and what's expensive, so we can set what stays warm on each box.
3. **One library.** Every output (image, clip, song, voice line, mesh, character) is an asset that remembers its
   prompt, its settings, and the assets it was made from.
4. **Modules, not apps.** No iframes. A module is a folder with a manifest, a Python backend and a JS panel.
5. **Stdlib first.** Python stdlib server plus sqlite, and plain JS with no build step. Heavy ML code runs in
   per-runtime worker processes (Wan2GP venv, LTX venv, Hunyuan3D venv), never in the server process.

## Ideas taken from the commercial tools
- **Google Flow:** *Ingredients*. Characters, settings and props are named, reusable assets you pull into any prompt
  with `@`. A *scene strip* puts clips in story order, with Extend (continue from the last frame) and a
  last-frame/first-frame continuity view. Every asset has "View prompt / Reuse prompt".
- **Meshy:** Image→3D returns 4 variants and you pick one to carry forward. Steps can run in any order on an
  asset (texture, remesh, rig, animate). Related assets are shown as a lineage tree.
- **Tripo:** A stage bar over the 3D viewer (Generate → Segment → Retopo → Texture → Rig), each stage marked
  done, out-of-date or not run. Remesh presets by use (game, print), with a live polycount readout.
- **Suno:** Each generation gives 2 *takes*; you keep one and drop the other. Song actions: Extend, Cover/Remix,
  Reuse prompt, Split stems. Make a *Persona* from a song's voice and style. A chat bar drives the tools in plain language.

Shared UI pattern: **left nav** (Library, then one entry per enabled module) · **center workspace** (results, takes,
viewer) · **right panel** (actions on the selected asset) · **bottom prompt bar** with `@ingredient` chips.

## Architecture
```
media-studio/
  studio/            core: server.py (routes), db.py (sqlite), jobs.py (queue), library.py,
                     probe.py (box capabilities), residency.py (model load/unload + timings), modules.py (registry)
  modules/<id>/      module.json, api.py, ui.js, workers/ (run inside a runtime venv)
  runtimes/          runner daemons: one long-lived process per runtime family that keeps a model loaded
                     (wangp_runner.py first; ltx, hunyuan3d later). JSON lines on stdin/stdout.
  web/               index.html (shell), shell.js, library.js, viewer, shared CSS
  box.toml           per-box config: name, port, enabled modules, runtime paths, peers
  data/              studio.db + assets/ (gitignored)
```

**Module manifest** (`module.json`): id, title, icon, `needs` (backends: cuda/rocm/cpu, min_vram_gb, paths that must
exist, services this box borrows), `models` (id, runtime, vram_gb, ram_gb), `actions` (what it can do to which asset kinds: e.g. image→video),
`ui` file. A path is absolute, or starts with `${runtime}` (box.toml's `[runtimes.<runtime>] repo`) or `${workers}`
(box.toml's `workers_dir`); a service is looked up in `[services.<name>]` and probed with a 2 s GET, so an app that is
down shows the module as unavailable rather than failing its jobs. At start the probe compares `needs` against the box.
Modules that can't run show as unavailable, with the reason.

**Residency manager:** a model is in one of these states: `disk → ram → vram`, plus `loading` / `unloading`.
- `POST /api/intent {module, model}` is sent by the UI on prompt focus or first keystroke (debounced). If the GPU is idle
  and no job is queued, the manager starts loading. If not, it records the intent and does nothing else.
- A submitted job always loads its model. Switching models unloads the current one first.
- Every transition writes a row to `timings` (model, from, to, seconds, vram_mib, ram_mib, box, ts).
  `/api/models` reports state plus median/p90 load times. Later: per-box keep-warm and RAM-pinning rules built from these numbers.

**Library:** sqlite tables `assets` (id, kind, path, project, created, prompt, params json, parents json, tags,
ingredient_name, favorite), `projects`, `jobs` (id, module, status, stage, progress, params, outputs, error, timings).

**Multiple boxes (later):** `box.toml` peers. A box can show a peer's modules and send jobs to it over HTTP.
Assets are copied back into the local library.

## Phases (Strata builds, Claude reviews + GPU-tests)
- **T1 core:** repo skeleton, sqlite, jobs queue, module registry, probe, server, a `demo` module with a fake runner.
- **T2 residency:** runner protocol, residency manager, intent API, timings, Models panel API, tested with the fake runner.
- **T3 shell UI:** nav, library grid and asset detail (lineage, view/reuse prompt), module panel loading, intent signals, jobs tray, Models panel.
- **T4 Wan2GP runner** + **image, music, voice** modules (takes/variants, music writer via LLM), plus the **chat** module (port turnaround app/chat.py).
- **T5 port** video (LTX), swap, objects/3D, characters from ~/Hunyuan3D-2/turnaround as modules.
- **T6 ingredients** (`@` mentions), scene strip, stage bar for 3D.
- **T7 installs:** jonsbo (CUDA, 8 GB module set), em680 (ROCm module set, replaces the hub), peers.
