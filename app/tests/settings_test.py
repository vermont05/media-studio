#!/usr/bin/env python3
"""The exact settings dict each module hands the Wan2GP runner, one example per action.

No GPU and no model is touched: the residency manager is replaced by a recorder that answers
defaults() with a WanGP-shaped factory dict and stores every settings dict a module builds. The factory
dict carries keys the modules never set, so a merge that dropped one would show up here.
Prints each dict as JSON: that output is what the module docs describe.
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio import config as config_mod, db, modules  # noqa: E402
from studio.errors import UserError  # noqa: E402

FACTORY = {  # a stand-in for WanGP's get_factory_settings(): keys the modules must not lose
    "model_type": "",
    "negative_prompt": "lowest quality, blur, jpeg artifacts, text",
    "num_inference_steps": 25,
    "guidance_scale": 1.0,
    "sample_solver": "unipc",
    "image_mode": 0,
    "resolution": "512x512",
    "batch_size": 1,
    "seed": -1,
    "repeat_generation": 1,
    "duration_seconds": 30,
    "audio_prompt_type": "",
    "custom_settings": {"timesignature": "4", "language": "en"},
}


class Recorder:
    """The residency manager as seen by a module: factory defaults in, recorded settings out, fake files."""

    def __init__(self):
        self.sent = []

    def defaults(self, model, on_progress=None):
        # The real residency.defaults takes an optional progress callback; voice/api.py passes one.
        return dict(FACTORY)

    def run(self, model, settings, out_dir, on_progress):
        self.sent.append((model, dict(settings)))
        count = max(1, int(settings.get("batch_size") or 1))
        files = []
        for index in range(count):
            path = Path(out_dir) / f"{model}-{index}.bin"
            path.write_bytes(b"not audio, not an image: a settings snapshot")
            files.append(str(path))
        return files


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-settings-"))
    text = (ROOT / "tests" / "box.example.toml").read_text().replace('data_dir = "data"', f'data_dir = "{tmp / "data"}"', 1)
    config_path = tmp / "box.toml"
    config_path.write_text(text)
    config = config_mod.load(config_path)
    for folder in (config["data_dir"], config["assets_dir"], config["jobs_dir"]):
        Path(folder).mkdir(parents=True, exist_ok=True)
    db.init(config["db_path"])

    def asset(kind, name):
        """A library asset a module can point at (edit's image, cover/clone's audio)."""
        path = Path(config["assets_dir"]) / f"source-{name}.bin"
        path.write_bytes(b"a source file for the settings snapshot")
        return db.insert_asset({"id": f"source-{name}", "kind": kind, "path": str(path),
                                "created": time.time(), "prompt": f"source {kind}"})

    image_asset = asset("image", "fox")
    audio_asset = asset("audio", "voice")
    second_asset = asset("audio", "voice2")

    examples = [
        ("image", "generate", {"prompt": "a red fox in a snowy courtyard at dusk", "model": "z_image_twinflow_turbo",
                               "shape": "Landscape", "count": 2, "seed": 7}),
        ("image", "edit", {"prompt": "make it night, snow falling", "model": "qwen_image_edit_plus_20B",
                           "shape": "Landscape", "count": 1, "seed": 7, "inputs": [image_asset["id"]]}),
        ("music", "song", {"idea": "a folk song about a red fox at dusk", "length": "1 min",
                           "instrumental": False, "lyrics": "[Verse]\na red fox in the snow\n[Chorus]\ndusk",
                           "caption": "folk, female vocals, warm", "seed": 5}),
        ("music", "cover", {"idea": "same lyrics, played faster", "length": "30 s", "instrumental": True,
                            "lyrics": "[Instrumental]", "caption": "folk, fiddle, brisk", "seed": 5,
                            "inputs": [audio_asset["id"]]}),
        ("voice", "speak", {"text": "Hello there, this is designed.", "model": "omnivoice", "mode": "design",
                            "instruct": ["female", "young adult", "low pitch", "british accent"],
                            "language": "auto", "seed": 3}),
        ("voice", "speak", {"text": "Hello there.", "model": "omnivoice", "mode": "clone", "language": "auto",
                            "seed": 3, "inputs": [audio_asset["id"]]}),
        ("voice", "speak", {"text": "Whoever speaks here is up to the model.", "model": "omnivoice",
                            "mode": "random", "language": "auto", "seed": 3}),
        ("voice", "speak", {"text": "Speaker 1: Are you ready?\nSpeaker 2: I have been ready.",
                            "model": "omnivoice", "mode": "dialogue", "voice_ids": [audio_asset["id"],
                            second_asset["id"]], "language": "English", "seed": 3}),
        ("voice", "speak", {"text": "Hello there, this is a design voice.", "model": "qwen3", "mode": "design",
                            "voice": "a low warm male voice, unhurried", "language": "auto", "seed": 3}),
        ("voice", "speak", {"text": "This one uses a preset speaker.", "model": "qwen3", "mode": "preset",
                            "voice": "serena", "language": "english", "seed": 3}),
        ("voice", "speak", {"text": "Chatterbox clones that clip.", "model": "chatterbox", "mode": "clone",
                            "language": "en", "speed": 1.2, "seed": 3, "inputs": [audio_asset["id"]]}),
        ("voice", "clone_from", {"text": "Now I sound like that clip.", "mode": "clone",
                                 "reference_text": "the words the reference clip says", "language": "auto",
                                 "seed": 3, "inputs": [audio_asset["id"]]}),
        ("voice", "transcribe", {"inputs": [audio_asset["id"]]}),
    ]

    manifests = {m["id"]: m for m in modules.scan(config["modules_dir"])}
    failures = []
    for module_id, action, body in examples:
        api = modules.load_api(manifests[module_id])
        recorder = Recorder()
        job_dir = tmp / f"job-{len(recorder.sent)}-{action}"
        job_dir.mkdir(parents=True, exist_ok=True)
        ctx = modules.make_ctx(config, {"id": "snapshot", "module": module_id, "action": action},
                               job_dir, lambda *a: None, lambda *a: None)
        ctx.residency = recorder
        try:
            params = api.create(action, body, ctx)
            outputs = api.run({"id": "snapshot", "module": module_id, "action": action, "params": params}, ctx)
        except Exception as error:  # a module that cannot build its settings is a test failure
            failures.append(f"{module_id}/{action}: {type(error).__name__}: {error}")
            continue
        if len(recorder.sent) < 1:
            failures.append(f"{module_id}/{action}: the module never called residency.run()")
            continue
        for index, (model, settings) in enumerate(recorder.sent):
            print(f"--- {module_id}/{action} -> runtime model {model!r} "
                  f"({len(outputs)} asset(s) back: {sorted({o['kind'] for o in outputs})})")
            print(json.dumps(settings, indent=2, sort_keys=True))
            lost = [key for key in FACTORY if key not in settings]
            if lost:
                failures.append(f"{module_id}/{action}: settings lost factory keys {lost}")
            if settings.get("model_type") != model:
                failures.append(f"{module_id}/{action}: model_type {settings.get('model_type')!r} != {model!r}")
    if failures:
        for line in failures:
            print(f"== FAILED: {line}")
        raise SystemExit(1)
    print(f"== SETTINGS TEST OK ({len(examples)} examples, no GPU touched)")
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
