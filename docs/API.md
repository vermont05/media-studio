# Media Studio HTTP API

One API on every box: lianli (16 GB NVIDIA), jonsbo (8 GB NVIDIA), em680 (8 GB AMD/ROCm), or any box with
8 GB+ of VRAM. A client (world claw, scripts, the web UI) never needs to know which GPU is behind it: it asks
the box what it can do (`GET /api/modules`), uploads inputs, creates jobs and polls them.

Written 2026-11-30 from `studio/server.py`, `studio/jobs.py` and `studio/capabilities.py`. World claw uses `:8091`.

## Basics
- Base URL: `http://<box>:<port>`. Today: lianli `:8091`. After the T7 install: `:8090` on every box.
- Bodies are JSON (`Content-Type: application/json`), except uploads (raw bytes) and chat (an SSE stream back).
- Every id (job, asset, scene, voice, model) is a plain name: `[A-Za-z0-9][A-Za-z0-9._-]{0,79}`.
- Errors are always `{"error": "<sentence a person can read>"}` with:
  `400` the body couldn't be parsed · `404` no such thing · `422` a valid request that can't be done
  (bad field, module not runnable on this box, not enough free VRAM) · `500` a bug (the message names the exception).
- No auth: LAN only.

## 1. What this box can do
### `GET /api/modules`: the machine-readable catalog (use this first)
```json
{"modules": {
  "<module>": {"title": "Video", "runnable": true, "reason": "",
    "actions": {"<action>": {
      "label": "Generate video", "input_kinds": ["image"], "output_kind": "video",
      "models": ["..."],                  // when the action picks a model
      "job": true,                        // false: it has its own endpoint (chat, scenes export)
      "endpoint": "POST /api/chat",       // only when job is false
      "internal": true,                   // continuation steps; never call these directly
      "params": {"<field>": {"type": "string|int|number|bool|enum|list|object|voice_id|asset_id",
                 "required": true, "default": ..., "choices": [...], "min": 0, "max": 10, "max_length": 2000,
                 "required_if": "model=qwen3,mode=design", "required_unless": "texts",
                 "choices_by_model": {...}, "item_type": "image_asset_id", "min_items": 1, "max_items": 1}}}}}}}
```
`runnable: false` comes with a `reason` ("Needs 12 GB of VRAM…", "Service 'turnaround' isn't answering…").
**This is how one client works on every box:** read `runnable` and the `choices`; don't hard-code them.

### `GET /api/box`
`{"name": "lianli", "probe": {backend: "cuda"|"rocm"|"cpu", gpu, vram_total_mib, vram_free_mib, ram_total_mib, disk_free_mib}, "modules": [...]}`

### `GET /api/models`: what's loaded and how long loads take
`{"models": {"<model id>": {"state": "vram"|"ram"|"disk", "runtime": "wangp", "last_used": ts, "vram_mib": n,
"transitions": {"ram->vram": {"count", "median_seconds", "p90_seconds"}, ...}}}, "vram_total_mib", "vram_free_mib",
"ram_available_mib", "ram_total_mib"}`. The medians are measured on this box, so they double as load ETAs.

- `POST /api/intent` `{"module": "image", "model": "qwen_image_21_turbo_7B"}`: "I'm about to use this":
  starts loading the model in the background so the next job skips the load. `model` defaults to the module's
  first. Returns `{"state": ...}`.
- `POST /api/models/<id>/unload` (VRAM → RAM) · `POST /api/models/<id>/evict` (out of RAM too). Body `{}`.

## 2. Inputs: upload to the library
`POST /api/upload`, raw file bytes as the body. Headers: `X-Filename: walk.mp4` (required; the suffix picks the
kind), optional `X-Tag: a,b`, optional `X-Parent: <asset id>`. Max 500 MB. Returns `{"asset": {id, kind, path, ...}}`.

| kind | suffixes |
|---|---|
| image | png jpg jpeg webp gif bmp |
| video | mp4 mov webm mkv |
| audio | mp3 wav m4a flac ogg |
| mesh | glb gltf obj fbx stl ply |
| text | txt md json csv |

`POST /api/assets/text` `{"text": "...", "prompt": "..."}` saves a text asset without a file.

## 3. Jobs
### `POST /api/jobs`
```json
{"module": "video", "action": "animate", "inputs": ["<asset id>"], "prompt": "...", "...": "the action's params"}
```
- `inputs`: library asset ids (upload first). Order matters where an action takes two (swap: video, then image).
- `@name` in `prompt` / `text` / `idea` pulls in a named ingredient (see 6); the asset joins the job's lineage.
- A request identical to a running one returns that job unless `"allow_duplicate": true`.
- Returns `{"job": Job}`. Jobs run one at a time per GPU; others wait as `queued`.

### Job
```json
{"id": "...", "module": "image", "action": "generate",
 "status": "queued|running|waiting|reviewed|done|failed|cancelled",
 "stage": "Swapping character", "progress": 0.42, "eta_seconds": 95.0,
 "steps": [{"name": "Load model", "state": "todo|running|done|skipped|failed", "started": ts, "finished": ts,
            "detail": "last log line", "fraction": 0.5, "typical_seconds": 9.2}],
 "params": {...}, "outputs": ["<asset id>", ...], "error": null, "meta": {"review": {...}},
 "created": ts, "started": ts, "finished": ts}
```
- `GET /api/jobs/<id>`: poll every 1–2 s. `GET /api/jobs?module=video&limit=50`: newest first.
- `GET /api/jobs/<id>/log?after=<byte offset>` → `{"text", "offset", "size"}` (tail the log; up to 64 KB per call).
- `POST /api/jobs/<id>/cancel` · `POST /api/jobs/<id>/retry` (body `{}`; retry makes a new job).
- **Review gate:** a job that needs a human decision stops as `waiting` with `meta.review = {"actions": [...], ...}`
  (e.g. characters stops for a pose check). Answer with `POST /api/jobs/<id>/review {"action": "<one of them>"}`.
- When `status` is `done`, `outputs` are asset ids: fetch them from `/files/<id>`.

## 4. Outputs: the library
- `GET /files/<asset id>`: the file (supports `Range`, so video seeks).
  `?thumb=1` a mesh's rendered picture · `?views=1` its 4-view strip · `?poster=1` a video's poster ·
  `?format=obj` a mesh as an OBJ+MTL+textures ZIP.
- `GET /api/assets/<id>` → `{"asset": {id, kind, path, prompt, params, meta, parents, created, tags, favorite, ...}}`.
  `meta` holds the output's facts (song title/lyrics/bpm, video size, mesh rig info, `rigged`, ...).
- `GET /api/assets?kind=&project=&q=&limit=60&before=<ts>&parent=&favorite=1&drafts=1&ingredients=1`
  (`grouped=1` gives one entry per creation instead: `{"groups": [...]}`; `GET /api/groups/<root id>` is one creation with its versions).
- `POST /api/assets/<id>` patches only `tags` (list), `favorite`, `ingredient_name`, `ingredient_type`, `project`.
- `POST /api/assets/<id>/delete` · `/keep {"keep": true}` (never drafted or trashed) · `/restore` (make this version current).
- Mesh helpers: `POST /api/assets/<id>/turn {"degrees": 90}` and `/front-view` (new versions, not edits).
- `GET /api/assets/<id>/qa`: a mesh's quality report.

## 5. Modules and actions
Everything below is also in `/api/modules` with exact limits. "8 GB" means jonsbo and em680; see 7.

| module | action | inputs | main params | output |
|---|---|---|---|---|
| image | `generate` | – | `prompt`*, `model` (`z_image_twinflow_turbo` fast / `qwen_image_21_turbo_7B` quality / `qwen_image_edit_plus_20B`), `shape` Square/Landscape/Portrait, `count` 1–4, `seed`, `enhance` | image ×count |
| image | `edit` | 1 image | same | image |
| video | `generate` | – | `prompt`*, `shape` (Landscape 16:9 / Portrait 9:16 / Square 1:1), `length` (Auto/3 s/5 s/8 s), `quality` (Fast (half res) / Standard), `seed`, `enhance` (LLM rewrites the prompt; default on) | video with sound |
| video | `animate` | 1 image (first frame) | same | video with sound |
| swap | `swap` | video, image | `target` (who to replace, default "person"), `length` 2/4/6 s, `prompt` | video + side-by-side compare |
| music | `song` | – | `idea`*, `length` 30 s–3 min, `instrumental`, `lyrics`, `caption`, `seed` | 2 audio takes; meta has title/lyrics/bpm/key |
| music | `cover` | 1 audio | same | audio |
| voice | `speak` | – | `text`* or `texts` (≤100 lines, outputs in the same order), `model` omnivoice/qwen3/chatterbox, `mode` clone/design/preset/random/dialogue, `voice` (saved voice id), `voice_ids` (dialogue), `description`, `instruct` traits, `language`, `speed`, `takes` 1–4, `steps`, `seed` | audio (wav) |
| voice | `clone_from` | 1 audio | same + clones that clip | audio |
| voice | `transcribe` | 1 audio/video | – | text |
| objects | `from_image` | 1 image | `engine` hunyuan/trellis, `texture` supratex/default/none, `name` | mesh (GLB) |
| objects | `from_views` | – | `views` {front,left,back,right: image ids}, `texture`, `fast` | mesh |
| objects | `retexture` | mesh, image | `name` | mesh |
| characters | `from_sheet` | 1 image | `engine` auto/pixal3d/multiview, `pose` drawn/apose/apose_view, `texture` native/supratex, `humanoid`, `hands`, `keep`, `name` | mesh; may stop at a pose review |
| characters | `analyze` / `redraw` | 1 image | `redraw`: `target` apose_view/apose_four/threequarter | – / image |
| characters | `autorig` | 1 mesh | `turn` 0/90/180/270, `humanoid` | rigged mesh |
| characters | `rig_markers` | 1 mesh | `markers` {chin, groin, Left/Right Elbow/Wrist/Knee: [x,y,z]} | rigged mesh |
| characters | `export_clips` | 1 rigged mesh | `clips`: Mixamo clip ids (≤50) | mesh with baked animations |

\* required. `seed: -1` = random.

**Characters** drives the turnaround app (`[services.turnaround]` in box.toml); when that app is down the module
reports `runnable: false` with the reason.

## 6. Other endpoints
- **Chat** `POST /api/chat {"messages": [{"role": "user", "content": "..."}], "system": "optional"}` → a
  `text/event-stream` of `data: {"delta": "..."}` lines. It never queues behind GPU jobs (the LLM is a separate server).
- **Ingredients** (named reusable assets for `@mentions`): name one with
  `POST /api/assets/<id> {"ingredient_name": "hero", "ingredient_type": "character"}`; list with `GET /api/ingredients?q=`.
- **Voices**: `GET /api/voices` · `POST /api/voices {"asset", "name", "ref_text", "start", "end", "language"}` (cut
  a voice from a clip) · `POST /api/voices/design {...}` · `POST /api/voices/from_output/<asset id> {"name"}` ·
  `POST /api/voices/<id> {"name", "ref_text", "language"}` · `POST /api/voices/<id>/remove`.
- **Scenes** (clips in story order): `GET/POST /api/scenes` `{"name", "project", "clips": [{"asset", "trim_in", "trim_out"}]}` ·
  `GET/POST /api/scenes/<id>` · `POST /api/scenes/<id>/export` (a job; output is one video) ·
  `POST /api/scenes/<id>/delete` · `POST /api/scenes/frame {"asset", "at": "last"|seconds}` (a frame as an image, for Extend).
- **Mixamo clips**: `GET /api/mixamo/<file>` (the clip library; only on boxes that have it).
- `GET /api/services`: the addresses of the apps this box borrows.

## 7. What differs per box (and what a client should do about it)
The routes, fields and job flow are the same everywhere. Three things change:

1. **Which modules/actions are runnable**: read `/api/modules`. Expected:

   | | lianli 16 GB NVIDIA | jonsbo 8 GB NVIDIA | em680 8 GB AMD |
   |---|---|---|---|
   | chat, music, voice (all models), image (all models) | yes | yes | yes |
   | objects (Hunyuan shape) | yes | yes | yes |
   | characters (Pixal3D native) | yes | yes (low_vram, 1024) | yes (em680's Pixal3D build) |
   | video | LTX-2.5 official, 720p | 8 GB engine (below) | 8 GB engine (below) |
   | swap | yes | yes: verified under a 7.5 GB cap, profile 5 | yes, slow: 2 s clip in ~40 min |

2. **Choices inside an action**: e.g. on 8 GB boxes `video.quality` / `shape` / `length` only lists what fits.
   Pick from the catalog's `choices`, never a hard-coded value.
3. **Speed.** `eta_seconds` and each step's `typical_seconds` come from this box's own history, so show those
   rather than fixed estimates.

### Video on 8 GB cards
lianli runs LTX-2.5's official pipeline (22B transformer, fp8-cast or nvfp4, weights streamed from disk). On 8 GB
the video module uses the optimisations proven in em680's video app. **Status 2026-11-30:** they run today in
em680's own app (`~/videogen`); wiring them into this studio's video module is step 3 of `docs/PLAN-8gb.md`.
- **LTX 22B distilled as a Q4_K_M GGUF inside WanGP** (`ltx2_22B_distilled_gguf_q4_k_m`, 8 steps, sound included),
  streamed by MMGP instead of the official loader.
- **480p presets** (832×480 / 480×832) as Standard on 8 GB; 720p stays available where it fits.
- **The text encoder off the main GPU**: on em680 the Gemma-3 12B encoder runs on the 680M iGPU (Q4 GGUF via
  llama.cpp), prompt encoding ~250 s → ~80 s, and that process exits after each encode to give back its ~8 GB.
  A box without a second GPU uses WanGP's int8 Gemma.
- **Native GGUF kernels** on AMD (`WGP_GGUF_LLAMACPP_CUDA=1`, `…LINEAR_MODE=cublas` → hipBLASLt): LTX denoise
  427 s → 256 s on em680.
- Draft models that always fit: Wan2.2 TI2V 5B (`ti2v_2_2`) and FastWan (3 steps).
- Measured on em680 (RX 7600M XT): LTX Q4, 832×480, 169 frames (7 s at 24 fps), 8 steps: **226–479 s** per clip.
  For comparison, the official pipeline on lianli: ~205 s for an animate job.

The client sees the same `video.generate` / `video.animate`; only the shapes/lengths it may pick and the time change.

### Swap on 8 GB cards
Same `swap.swap` job: SAM3 masks the target in every frame, then Wan2.2 Animate 14B (int8, + relighting LoRA)
in Replace mode at 832×480, streamed block by block from RAM. 8 GB boxes use WanGP memory profile 5.
lianli reference: 2 s clip in 428 s. **Verified 2026-11-30 for an 8 GB NVIDIA card:** lianli with VRAM held so only
7.5 GB was free, profile 5: 2 s clip (45 frames, 832×480, 20 steps) in **406 s, worker peak 4.7 GB VRAM**, same
quality as the 16 GB run. Masking (SAM3) 30 s of that.
**Verified 2026-11-30 on em680 (RX 7600M XT 8 GB, ROCm), profile 5:** same clip in **2389 s (~40 min)**: masking 92 s,
model load + pose + text 75 s, 20 denoising steps at 108 s each (GPU 92% busy: compute-bound), output as good.
Two things that matter on AMD: (1) nothing else may hold system RAM. With the Qwen 35B iGPU server up (14 GB of
GTT) the run paged and steps took 172 s with the GPU 17% busy. (2) onnxruntime has no GPU provider there, so the
pose step runs through `runtimes/ort_on_torch.py` (ONNX → torch on the GPU, 7× faster than CPU on lianli's test). If a box can't run it, `runnable` is false and (after T7 peers) the job is
forwarded to a box that can, so the API stays the same.

## 8. A complete example (swap)
```bash
B=http://lianli:8091
V=$(curl -s -X POST $B/api/upload -H 'X-Filename: walk.mp4' --data-binary @walk.mp4 | jq -r .asset.id)
I=$(curl -s -X POST $B/api/upload -H 'X-Filename: hero.png' --data-binary @hero.png | jq -r .asset.id)
J=$(curl -s -X POST $B/api/jobs -H 'Content-Type: application/json' \
     -d "{\"module\":\"swap\",\"action\":\"swap\",\"inputs\":[\"$V\",\"$I\"],\"length\":\"4 s\"}" | jq -r .job.id)
while :; do S=$(curl -s $B/api/jobs/$J); st=$(jq -r .job.status <<<"$S")
  echo "$st $(jq -r '.job.stage // ""' <<<"$S") eta=$(jq -r .job.eta_seconds <<<"$S")"
  case $st in done|failed|cancelled) break;; esac; sleep 2; done
for id in $(jq -r '.job.outputs[]' <<<"$S"); do curl -s -o "$id.mp4" $B/files/$id; done
```

## The chat model shares the GPU (lianli)

Where `studio.toml` `[llm]` has `vram_gb`, the studio loads and unloads the chat model itself, through the model
server's `/v1/load` and `/v1/unload` (lianli: the always-on proxy on :8900, Basalt, Inkling 2 Mini). One GPU owner:

| to | call | what happens |
|---|---|---|
| switch to chat | `POST /api/intent {"module": "chat"}` (the Chat tab sends this when it opens) | the studio model is unloaded, the chat model loads now (~10 s from RAM) |
| chat | `POST /api/chat` | answered by the chat model, loading it first if needed; while a job runs it answers 4xx "the GPU is busy" |
| switch back | any job (`POST /api/jobs`), or `POST /api/models/chat-llm/unload` | the chat model is unloaded before the job's model loads |

A job also forgets an earlier switch-to-chat, so the GPU isn't handed back to chat when the queue empties.
Prompt enhancing and song lyrics use the same chat model (loaded before the job's own model, then swapped out).
