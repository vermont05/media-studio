# Runner protocol

A runner is a long-lived subprocess for one runtime family (wangp, ltx, ...), started by the server
with that runtime's python (`box.toml` `[runtimes.<name>] python + runner`). It keeps a model loaded
between requests so a second run doesn't pay the load again.

Communication is **JSON lines over stdin/stdout**: one JSON object per line in, event objects out.
Lines on stdout that aren't JSON are log text: read and ignore them.

## Requests (in)

Every request carries `"id": n` (an int, increasing per process); events answer with the same id.

| op | fields | meaning |
|---|---|---|
| `load` | `model` | load the model into VRAM (from disk, from RAM, or keep if already there) |
| `unload` | | drop the current model from VRAM, keep it in RAM if the runtime can |
| `evict` | | free RAM as well: forget the model entirely |
| `run` | `model`, `settings` (dict), `out_dir` | run the model; write outputs into `out_dir` |
| `defaults` | `model` | this runtime's factory settings for the model, as a dict (the base a module builds its `settings` on) |
| `status` | | report what is loaded right now |
| `cancel` | | stop the op currently running as soon as it can |
| `quit` | | exit the process |

`unload`, `evict`, `cancel`, `quit` need no `id`; send one with `{"id": n, ...}` anyway, the runner ignores extra keys.

## Events (out)

- `{"id": n, "event": "progress", "stage": str, "fraction": f}` — any number of these, f in 0..1
- `{"id": n, "event": "done", ...}` — the op finished; `load` done carries `vram_mib` and `ram_mib` (int),
  `run` done carries `"files": [paths]`, `status` done carries `{"model": id|null, "state": "vram"|"ram"|"disk"}`,
  `defaults` done carries `{"settings": {...}}`
- `{"id": n, "event": "error", "message": str}` — the op failed, or was cancelled (message contains "cancel")

After an `error` the op is over: the residency manager records the model as back on disk and, for a
cancelled intent load, the queued job proceeds to load its own model.

## The fake runner

`app/tests/fake_runner.py` simulates all of this with sleeps: load from disk 3 s, from RAM 0.5 s, unload 0.2 s,
run 2 s with 4 progress steps, and writes one small text file per run. It answers `status` truthfully about
its own simulated state. `--slow` multiplies every delay 4x (for watching progress from the UI).
