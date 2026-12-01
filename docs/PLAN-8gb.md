# Media Studio on 8 GB: jonsbo (RTX 5060 8 GB) and em680 (RX 7600M XT 8 GB)

Written 2026-11-30. About 90% comes from lianli's `~/media-studio` and 10% from em680's per-app studios.
This builds on `docs/tasks/T7-install.md`, which already specs `install.sh`, `detect_box.py`, peers and the em680
cut-over. This plan says what changes so that the same code runs well on an 8 GB card.

## Principle: one codebase, many boxes
There is no fork and no second studio: the same repo is installed on every box, and **`box.toml` holds every
difference** between them. That keeps the API that world claw already drives (`/api/modules`
(`studio/capabilities.py`), `/api/jobs`, `/api/assets`, …) identical on every box, so the harness can point at any
of them, or at whichever box is free.

All three boxes have 32 GB of RAM, so system RAM is no longer the problem. The work is:
(a) config that assumes 16 GB, (b) three heavy paths that need 8 GB settings, (c) swap.

## What comes from lianli unchanged (the 90%)
Everything in the core: server, sqlite library + lineage, jobs/residency (one model in VRAM at a time,
timed loads), the WanGP runner, the T18–T23 UI (top tabs, stepper, preview/Look row), ingredients, scenes,
Mixamo, the rigging pipeline (CPU), QA checks, e2e tests.
Modules that fit 8 GB as they are: chat (remote LLM), music (ACE-Step ~6 GB), voice (all TTS models; Nemotron
Transcribe is a 30B-A4B MoE with int4/int8 experts streamed by MMGP; em680 already runs voice), image (Z-Image,
Qwen Image 2.1, Edit: WanGP streams them from RAM), Hunyuan3D shape (5.7 GiB peak, proven on em680).

## What comes from em680 (the 10%)
Read on em680 on 2026-11-30 (`~/videogen`, `~/meshgen`, `~/src/pixal3d`, `~/studiohub`).

| # | em680 piece | Why it matters on 8 GB | Bring over as |
|---|---|---|---|
| 1 | **LTX through WanGP as a Q4 GGUF**: `ltx2_22B_distilled_gguf_q4_k_m`, 8 steps, sound included (`videogen/studio/app.py`) | lianli runs the official LTX pipeline with the bf16 transformer (42 GB file) + fp8-cast, which does not fit 8 GB. The GGUF runs in the WanGP runner that is already resident. | A model entry in `modules/video/module.json` with `runtime: wangp`; box.toml picks `video.engine = "wangp-gguf"` (8 GB) or `"ltx-official"` (lianli). |
| 2 | **Small fallback video models**: Wan2.2 TI2V 5B (`ti2v_2_2`, 20 steps) and FastWan (`ti2v_2_2_fastwan`, 3 steps), 480p presets `832x480` / `480x832` | Quick drafts that always fit; the int8 5B file is already on em680. | Extra choices in the video module, shown only where they are enabled. |
| 3 | **A memory profile per model** (`memory_profile=5` override for H3 Ref2VA) | lianli sets one global `profile = 4`, which is tuned for 16 GB. On 8 GB the 14B models need 5. | A `profile` field per model in `module.json`, overridable in box.toml `[profiles]`; the runner passes it as WanGP's `overrides`. |
| 4 | **Native Pixal3D at 8 GB**: `inference.py --low_vram --resolution 1024`, memory-efficient SDPA, `PIXAL_ONESHOT=1` (the process exits after each job), DINOv3 + MoGe-2 + NAF stored locally (`meshgen/DEPENDENCIES.md`) | lianli's `~/pixal3d-native/run.py` already has low_vram, but it peaked at 14.7 GB there and also allows 1536. | On 8 GB boxes: lock resolution to 1024, run one-shot, `HF_HUB_OFFLINE=1` with the model paths from DEPENDENCIES.md. Check the peak first (see "Tests"). |
| 5 | **ROCm environment** (`ROCR_VISIBLE_DEVICES=1`, `ROCPROFILER_REGISTER_ENABLED=0`, `MIOPEN_FIND_MODE=FAST`, `TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL=1`, unset `HSA_OVERRIDE_GFX_VERSION`) | Without AOTriton, SDPA falls back to the math path: 17.9 GB instead of 0.25 GB for 20k tokens. | `[runtimes.<x>.env]` in em680's box.toml (already in T7 step 3). |
| 6 | **The hub's "one GPU owner" switch with visible progress** (`studiohub/hub.py`, `egpu-start`) | Same idea as residency, but it also covers *non-WanGP* GPU users (the llama-server chat model, sd-server, the ACE-Step API). | On em680 only: residency must stop or ask the chat model (`prism-proxy` :8900 → llama-server :8101) before a big GPU job and restart it afterwards. A `[gpu_tenants]` entry in box.toml with stop/start commands. |
| 7 | Music library + Movie Workshop (`~/movie-editor`, a CPU editor running as a systemd service) | The library must be imported (T7). The editor overlaps with Scenes. | Import the library. Leave the editor running as it is; merging it into Scenes is a separate decision. |

Not brought over: the iframe hub, per-app ports 8101–8106, sd-server / the ACE-Step HTTP API / the OmniVoice venv
(lianli's WanGP modules do the same jobs), and the ROCm-only speedups (Gemma text encoder on the 680M iGPU, native
GGUF HIP kernels). The last two may stay in em680's own box.toml as runner env, but no code depends on them.

## Config changes (all in `box.toml`, defaults stay lianli's)
```toml
# jonsbo
min_free_vram_mib = 6500        # 8000 blocks every video/swap/3D job on an 8 GB card (em680 uses 6500)
[runtimes.wangp]
profile = 5                      # default for 8 GB; per-model overrides in module.json
[video]
engine = "wangp-gguf"           # LTX Q4 GGUF + Wan 5B/FastWan; "ltx-official" stays on lianli
max_resolution = "1280x720"
[mesh]
pixal3d_resolution = 1024
```
A manifest model entry gets `vram_gb_8gb_ok: true|false` (or a `fits` list). `detect_box.py` then hides choices
that don't fit, and Nemotron's 24/40 GB numbers in `voice/module.json` get corrected to measured values.

## Storage (network disk later)
`data_dir` is already one setting. Two rules for when it moves to a shared disk:
- **Asset files** (`data/assets/`) can live on the network disk; every box sees the same files.
- **sqlite must not be shared** over NFS/SMB: two servers writing one `studio.db` over the network will corrupt it.
  Either one box owns the library and the others are peers (T7: peer jobs copy outputs into the owner's library),
  or each box keeps its own db and assets get a stable content-hash id so the boxes agree on which file is which.
  The first is simpler and matches T7. Recommended: **lianli owns the library**; jonsbo and em680 run jobs and
  send results back.

## Video swap on 8 GB (the missing piece)
Today (lianli): `~/ltx-studio/swap/swap_worker.py`, WanGP. Stage 1 is a SAM3 "Magic Mask" of the target
("person") per frame. Stage 2 is **Wan2.2 Animate 14B** (`wan2.2_animate_14B_quanto_bf16_int8`, 17.9 GB) in
Replace mode + the relighting LoRA (2.9 GB), at 832×480, 20 steps, profile 4, clips of 2/4/6 s.
em680 has none of it (no Animate weights, and only 19 GB of disk free, 96% full).

Why it should fit 8 GB: WanGP streams the 14B transformer block by block from RAM (int8 blocks are ~0.45 GB),
so VRAM holds one block plus activations. At 480p and ≤81 frames that is a few GB. RAM: profile 4 pins
everything (~27 GB with umt5 + SAM3 + LoRA) on a 32 GB box, which is the risky part; profile 5 does not pin
everything up front.

**Result 2026-11-30 (step 2 done):** on lianli with only 7.5 GB of VRAM free, profile 5, the 2 s test clip took
406 s (the 16 GB run took 428 s), worker peak 4.7 GB VRAM (RAM not measured), and the output looks as good. So swap fits jonsbo
as it is: set `profile = 5` and lower the 8000 MiB floor. em680 (ROCm): **works**, 2 s clip in 2389 s (108 s/step, compute-bound) once the iGPU Qwen 35B was stopped
(with it running: 172 s/step, paging). Pose step on the GPU via `runtimes/ort_on_torch.py`. To make AMD usable:
a step-distill LoRA for Animate (4–8 steps instead of 20 would be ~3–5× faster), if one works; test before promising.

Steps:
1. **Make the profile a parameter** (swap/api.py already passes `--profile`; take it from box.toml) and change the
   floor to 6500.
2. **Run the swap worker under an 8 GB cap on lianli** (simulate jonsbo): hold ~8.3 GB of VRAM with a dummy process
   so ~7.5 GB is free, then run a 2 s and a 4 s clip with profile 5, then profile 4. Record peak VRAM, peak RAM and
   time. Needs lianli's GPU free: today the basalt LLM holds 15 GB.
3. If 480p/4 s fails: shorten to 2 s windows and join them (WanGP's sliding window / continue-from-last-frame), or
   try a 4–6-step distill LoRA so it spends less time per step (only if one works with Animate; test it).
4. Run it on jonsbo for real (copy the 4 checkpoint dirs: animate int8, relight LoRA, umt5-xxl, sam3; ~30 GB).
5. **Fallback = peer**: if it doesn't fit, jonsbo/em680 show Swap as "On lianli" (T7 peers) and the job runs there.
   Same API for world claw either way.
6. em680: Swap runs locally (verified, ~40 min per 2 s clip); a peer (lianli, ~7 min) is the fast option.

## Tests ("done" means each of these passed on the box itself)
- jonsbo: `detect_box.py` lists the expected modules; e2e suite `tests/e2e/run_all.py` with fakes passes.
- GPU, each once on jonsbo: image Fast + Quality, music take, voice clone + transcribe, Hunyuan shape, native
  Pixal3D 1024 (record peak), LTX GGUF 4 s 720p, Wan 5B draft, swap 4 s 480p (or peer).
- The world claw harness runs its normal flow against jonsbo's URL with no change in its code.
- em680 after cut-over: music library imported; the chat model is back up after a GPU job.

## Order of work
1. Config + manifest (profile per model, floor, fits flags, Nemotron numbers). Small; on lianli.
2. Swap under the 8 GB cap on lianli (needs the GPU free).
3. Video: the WanGP GGUF engine + 5B/FastWan choices.
4. T7 install on jonsbo (needs jonsbo's SSH/IP), then the GPU checks above.
5. Peers + library owner (lianli).
6. em680 cut-over (hub off, chat-model tenant rule, music import). The disk needs cleaning first.

## Open questions for the user
- Does world claw call lianli's `:8091` media-studio API or the turnaround app on `:8090`? The plan assumes `:8091`.
- Is it OK to free lianli's GPU (stop basalt) for the swap test, and when?
- jonsbo's address and SSH access.
- Is lianli the library owner, or will there be a separate NAS?
