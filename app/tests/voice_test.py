#!/home/vermont/Wan2GP/.venv/bin/python -I
"""The Voice module: OmniVoice settings per mode, saved voices (wav and video, cut), Save as voice,
transcribe, takes, and the EM680 import — on a temp data dir with the fake media runner (no GPU).

Run from the repo root:  /home/vermont/Wan2GP/.venv/bin/python -I tests/voice_test.py
(port 8097; the server it starts is the only process it stops.)
"""
import base64
import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"
PY = "/home/vermont/Wan2GP/.venv/bin/python"
FAKE_RUNNER = ROOT / "tests" / "e2e" / "fake_media_runner.py"
sys.path.insert(0, str(ROOT))

from studio import config as config_mod, db, modules  # noqa: E402
from studio import voices as voices_mod  # noqa: E402

OMNIVOICE_KEYS = {"model_type", "prompt", "alt_prompt", "audio_prompt_type", "model_mode",
                  "duration_seconds", "num_inference_steps", "guidance_scale", "temperature",
                  "pause_seconds", "seed", "repeat_generation"}


def request(path, data=None, headers=None, method=None):
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def get_json(path):
    status, body = request(path)
    assert status == 200, f"GET {path} -> {status}: {body[:200]}"
    return json.loads(body)


def post_json(path, payload):
    status, body = request(path, data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"}, method="POST")
    answer = json.loads(body) if body else {}
    return status, answer


def upload(name, data):
    status, body = request("/api/upload", data=data, method="POST",
                           headers={"X-Filename": name, "Content-Type": "application/octet-stream"})
    assert status == 200, f"upload {name} -> {status}: {body[:200]}"
    return json.loads(body)["asset"]


def wav_bytes(seconds=3, tone=220):
    """A real wav (a tone) written with struct, like the e2e fake runner makes its outputs."""
    rate = 8000
    frames = bytearray()
    for index in range(int(rate * seconds)):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * tone * index / rate)))
    return (b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) +
            b"data" + struct.pack("<I", len(frames)) + frames)


def mp4_bytes(seconds=2):
    """A tiny real mp4 with an audio track (ffmpeg), for the video-to-voice path."""
    tmp = Path(tempfile.mkdtemp(prefix="voice-mp4-")) / "clip.mp4"
    answer = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                             f"testsrc=duration={seconds}:size=64x64:rate=5", "-f", "lavfi", "-i",
                             f"sine=frequency=300:duration={seconds}", "-c:v", "libx264", "-pix_fmt",
                             "yuv420p", "-c:a", "aac", str(tmp)], capture_output=True, text=True, timeout=120)
    assert answer.returncode == 0, f"ffmpeg made no mp4: {answer.stderr[-300:]}"
    return tmp.read_bytes()


def wait_job(job_id, seconds=120):
    deadline = time.time() + seconds
    while time.time() < deadline:
        job = get_json(f"/api/jobs/{job_id}")["job"]
        if job["status"] in ("done", "failed"):
            return job
        time.sleep(0.4)
    raise SystemExit(f"job {job_id} never finished: {job['status']} {job.get('error')}")


def voice_of(name):
    match = [item for item in get_json("/api/voices")["voices"] if item["name"] == name]
    assert match, f"@{name} is not a saved voice: {[item['name'] for item in get_json('/api/voices')['voices']]}"
    return match[0]


def load_voice_api():
    manifest = modules.manifest_for("voice", config_mod.load(ROOT / "box.toml"))
    spec = importlib.util.spec_from_file_location("voice_api_under_test", Path(manifest["_dir"]) / "api.py")
    api = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = api
    spec.loader.exec_module(api)
    return api


def main():
    api = load_voice_api()
    base = {"model_type": "", "negative_prompt": "", "num_inference_steps": 25, "guidance_scale": 1.0,
            "seed": -1, "repeat_generation": 1, "duration_seconds": 30, "audio_prompt_type": "",
            "sample_solver": "unipc"}

    print("== OmniVoice settings per mode (the exact dicts the runner gets)")
    refs = [{"path": "/data/assets/voice-a.wav", "ref_text": "the words the reference says"},
            {"path": "/data/assets/voice-b.wav", "ref_text": "second speaker words"},
            {"path": "/data/assets/voice-c.wav", "ref_text": "third speaker words"}]
    cases = {
        "clone": {"text": "Hello there.", "model": "omnivoice", "mode": "clone",
                  "voice_ids": ["v-a"], "reference_text": "", "seed": 7},
        "design": {"text": "Hello there.", "model": "omnivoice", "mode": "design",
                   "instruct": ["female", "young adult", "low pitch", "british accent"], "seed": 7},
        "random": {"text": "Hello there.", "model": "omnivoice", "mode": "random", "seed": 7},
        "dialogue": {"text": "Speaker 1: Are you ready?\nSpeaker 2: I have been ready for years.",
                     "model": "omnivoice", "mode": "dialogue", "voice_ids": ["v-a", "v-b"], "seed": 7},
    }
    settings = {}
    for name, body in cases.items():
        form = api._form(body)
        used = refs[:len(form["voice_ids"])] if form["voice_ids"] else refs[:1]
        if not form["voice_ids"]:
            form["voice_ids"] = []
        built = api.omnivoice_settings(base, form, used if form["mode"] in ("clone", "dialogue") else [])
        settings[name] = built
        print(f"--- omnivoice {name}")
        print(json.dumps(built, indent=2, sort_keys=True))
        missing = [key for key in OMNIVOICE_KEYS if key not in built]
        assert not missing, f"{name} settings miss {missing}"
        assert built["model_type"] == "omnivoice" and built["prompt"] == body["text"]
    assert settings["clone"]["audio_prompt_type"] == "A" and settings["clone"]["audio_guide"].endswith("voice-a.wav")
    assert settings["clone"]["alt_prompt"] == "the words the reference says"
    assert settings["design"]["audio_prompt_type"] == ""
    assert settings["design"]["alt_prompt"] == "female, young adult, low pitch, british accent"
    assert settings["random"]["audio_prompt_type"] == "" and settings["random"]["alt_prompt"] == ""
    assert settings["dialogue"]["audio_prompt_type"] == "AB"
    assert settings["dialogue"]["audio_guide2"].endswith("voice-b.wav")
    assert "audio_guide3" not in settings["dialogue"]
    assert settings["dialogue"]["alt_prompt"].startswith("Speaker 1: ")
    assert all(key in settings["clone"] for key in ("num_inference_steps", "guidance_scale", "duration_seconds"))
    three = api.omnivoice_settings(base, api._form(dict(cases["dialogue"], voice_ids=["v-a", "v-b", "v-c"],
                                                        text="Speaker 1: a\nSpeaker 2: b\nSpeaker 3: c")), refs)
    assert three["audio_prompt_type"] == "ABD" and three["audio_guide3"].endswith("voice-c.wav")
    print("   3-speaker dialogue: audio_prompt_type ABD, audio_guide3 set")

    print("== Qwen3-TTS and Chatterbox keep their own keys")
    print(json.dumps(api.qwen3_settings(base, api._form({"text": "hi", "model": "qwen3", "mode": "design",
                                                          "voice": "a low warm male voice"})), indent=2, sort_keys=True))
    print(json.dumps(api.chatterbox_settings(base, api._form({"text": "hi", "model": "chatterbox", "mode": "clone",
                                                               "voice_ids": ["v-a"], "language": "en",
                                                               "speed": 1.4}), "/data/assets/voice-a.wav"),
                     indent=2, sort_keys=True))

    print("== form rules the panel relies on")
    try:
        api._form({"text": "x", "model": "omnivoice", "mode": "dialogue", "voice_ids": ["v-a", "v-b"]})
        raise AssertionError("dialogue without Speaker lines was accepted")
    except Exception as error:
        assert "Speaker 1:" in str(error), error
    try:
        api._form({"text": "x", "model": "omnivoice", "mode": "design", "instruct": ["female", "male"]})
        raise AssertionError("two genders were accepted")
    except Exception as error:
        assert "gender" in str(error), error
    try:
        api._form({"text": "x", "model": "chatterbox", "mode": "design"})
        raise AssertionError("chatterbox accepted a mode it does not have")
    except Exception as error:
        assert "clone" in str(error), error
    assert api._form({"text": "x", "model": "omnivoice", "mode": "clone", "voice_ids": ["v-a"],
                      "instruct": ["female", "japanese accent"]})["instruct"] == ["female"]

    # ---------------- the server side ----------------
    tmp = Path(tempfile.mkdtemp(prefix="studio-voice-"))
    print(f"== temp dir: {tmp}")
    data_dir = tmp / "data"
    modules_dir = tmp / "modules"
    shutil.copytree(ROOT / "modules", modules_dir)
    for manifest in modules_dir.glob("*/module.json"):
        data = json.loads(manifest.read_text())
        for model in data.get("models") or []:
            model["runtime"] = "fake"
        manifest.write_text(json.dumps(data, indent=2))
    (data_dir).mkdir(parents=True, exist_ok=True)
    cfg = data_dir / "box.toml"
    cfg.write_text(f'data_dir = "{data_dir}"\nport = {PORT}\nmodules_dir = "{modules_dir}"\n\n'
                   f'[runtimes.fake]\npython = "{PY}"\nrunner = "{FAKE_RUNNER}"\n')
    config = config_mod.load(cfg)
    for folder in (config["assets_dir"], config["jobs_dir"]):
        Path(folder).mkdir(parents=True, exist_ok=True)
    db.init(config["db_path"])

    # -I is not usable with -m: isolation drops the cwd, so studio.server is importable only without it
    # (the e2e harness starts the server the same way; the test scripts themselves keep -I).
    server = subprocess.Popen([PY, "-m", "studio.server", "--config", str(cfg),
                               "--host", "127.0.0.1", "--port", str(PORT)], cwd=str(ROOT))
    try:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"{BASE}/api/box", timeout=3):
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise SystemExit("the server never answered")

        print("== add a voice from a wav, with a cut")
        clip = upload("narrator.wav", wav_bytes(3, 200))
        status, made = post_json("/api/voices", {"asset": clip["id"], "name": "fox-voice",
                                                 "ref_text": "the words the reference says", "start": 0.5, "end": 2.0})
        assert status == 200, f"add voice -> {status}: {json.dumps(made)[:200]}"
        voice = made["voice"]
        assert voice["ingredient_type"] == "voice" and voice["ingredient_name"] == "fox-voice", voice
        assert voice["path"].endswith(".wav") and Path(voice["path"]).is_file()
        listed = voice_of("fox-voice")
        assert 1.2 <= listed["duration"] <= 2.0, f"the cut measured {listed['duration']}s of 3s"
        assert listed["ref_text"] == "the words the reference says"
        assert Path(voice["path"]).stat().st_size > 20000

        print("== machine-readable modules include the real voice choices")
        described = get_json("/api/modules")["modules"]
        speak = described["voice"]["actions"]["speak"]
        assert "elderly" in speak["params"]["instruct"]["choices"]
        assert len(speak["params"]["language"]["choices_by_model"]["omnivoice"]) > 600
        assert described["music"]["actions"]["song"]["params"]["length"]["choices"] == \
            ["30 s", "1 min", "2 min", "3 min"]

        print("== add a voice from an mp4 (its soundtrack), with a cut")
        video = upload("clip.mp4", mp4_bytes(2))
        assert video["kind"] == "video", video["kind"]
        status, made = post_json("/api/voices", {"asset": video["id"], "name": "jp-src", "ref_text": "",
                                                 "start": 0.2, "end": 1.2})
        assert status == 200, f"voice from video -> {status}: {json.dumps(made)[:200]}"
        from_video = made["voice"]
        assert from_video["kind"] == "audio" and from_video["path"].endswith(".wav")
        assert abs(voice_of("jp-src")["duration"] - 1.0) < 0.3, voice_of("jp-src")
        assert voice_of("jp-src")["ref_text"] == ""

        print("== cut rules")
        status, answer = post_json("/api/voices", {"asset": clip["id"], "name": "too-short", "start": 1.0, "end": 1.1})
        assert status == 422 and "at least" in answer.get("error", ""), answer
        status, answer = post_json("/api/voices", {"asset": clip["id"], "name": "Fox Voice!", "start": 0, "end": 1})
        assert status == 422 and "lowercase" in answer.get("error", ""), answer   # @names are slugs; the panel slugs them
        status, answer = post_json("/api/voices", {"asset": clip["id"], "name": "fox-voice", "start": 0, "end": 1})
        assert status == 422, answer   # the name is taken: unique per box
        status, answer = post_json("/api/voices", {"asset": clip["id"], "name": "cut-rule-voice", "start": 0, "end": 1})
        assert status == 200, answer
        voices_mod.remove_voice(answer["voice"]["id"])   # un-ingredient: the clip stays, the @name goes

        print("== speak (design, 2 takes) on the fake runner")
        status, job = post_json("/api/jobs", {"module": "voice", "action": "speak", "model": "omnivoice",
                                              "mode": "design", "text": "Hello there, this is designed.",
                                              "instruct": ["female", "low pitch"], "language": "auto",
                                              "takes": 2, "seed": 7, "steps": 16, "speed": 1.25,
                                              "denoise": True, "inputs": []})
        assert status == 200, json.dumps(job)[:300]
        done = wait_job(job["job"]["id"])
        assert done["status"] == "done", done["status"]
        outputs = done["outputs"]
        assert len(outputs) == 2, f"takes 2 gave {len(outputs)} outputs"
        names = [step["name"] for step in done["steps"]]
        assert "Load model" in names and "Speak take 1" in names and "Speak take 2" in names \
            and "Post-process" in names and "Save" in names, names
        assert all(step["state"] in ("done", "skipped") for step in done["steps"]), done["steps"]
        first = get_json(f"/api/assets/{outputs[0]}")["asset"]
        assert first["kind"] == "audio" and first["meta"]["mode"] == "design", first["meta"]
        assert first["params"]["takes"] == 2 and first["params"]["instruct"] == ["female", "low pitch"]
        for asset_id in outputs:   # the post-processed takes are real wavs, not the fake runner's bytes
            path = Path(get_json(f"/api/assets/{asset_id}")["asset"]["path"])
            assert path.read_bytes()[:4] == b"RIFF", f"{path} is not a wav after post-processing"

        print("== clone with an @-mentioned voice, and save as voice")
        status, job = post_json("/api/jobs", {"module": "voice", "action": "speak", "model": "omnivoice",
                                              "mode": "clone", "text": "Hello there, @fox-voice.",
                                              "language": "auto", "seed": 3, "inputs": []})
        assert status == 200, json.dumps(job)[:300]
        clone = wait_job(job["job"]["id"])
        assert clone["status"] == "done", clone
        assert clone["params"]["inputs"] == [voice["id"]], clone["params"]["inputs"]
        spoken = clone["outputs"][0]
        status, made = post_json(f"/api/voices/from_output/{spoken}", {"name": "taken-voice"})
        assert status == 200, json.dumps(made)[:200]
        saved = made["voice"]
        assert saved["id"] == spoken and saved["ingredient_type"] == "voice"
        assert saved["meta"]["voice"]["source"] == "output", saved["meta"]["voice"]
        assert voice_of("taken-voice")["ref_text"] == ""

        print("== design a saved Qwen voice, then clone two lines in one job")
        status, made = post_json("/api/voices/design", {"model": "qwen3", "name": "dusty-test",
            "description": "an elderly desert villager, warm raspy voice", "sample_text": "Back in my day.", "seed": 11})
        assert status == 200, made
        designed = made["voice"]
        assert designed["kind"] == "audio" and designed["ref_text"] == "Back in my day."
        assert designed["duration"] > 0 and voice_of("dusty-test")["id"] == designed["id"]
        status, submitted = post_json("/api/jobs", {"module": "voice", "action": "speak", "model": "qwen3",
            "mode": "clone", "voice": designed["id"], "texts": ["First line.", "Second line."], "denoise": False})
        assert status == 200, submitted
        batch = wait_job(submitted["job"]["id"])
        assert batch["status"] == "done" and len(batch["outputs"]) == 2, batch
        lines = [get_json(f"/api/assets/{asset_id}")["asset"] for asset_id in batch["outputs"]]
        assert [line["prompt"] for line in lines] == ["First line.", "Second line."]
        assert [line["meta"]["line_index"] for line in lines] == [0, 1]
        assert all(line["meta"]["duration"] > 0 and line["path"].endswith(".wav") for line in lines)

        print("== dialogue job")
        status, job = post_json("/api/jobs", {"module": "voice", "action": "speak", "model": "omnivoice",
                                              "mode": "dialogue",
                                              "text": "Speaker 1: Are you ready?\nSpeaker 2: I have been ready.",
                                              "voice_ids": [voice["id"], from_video["id"]],
                                              "language": "English", "seed": 4, "inputs": []})
        assert status == 200, json.dumps(job)[:300]
        talk = wait_job(job["job"]["id"])
        assert talk["status"] == "done", talk["status"]

        print("== rename, transcript fix, and un-ingredient")
        status, edited = post_json(f"/api/voices/{voice['id']}", {"name": "fox-voice-2",
                                                                  "ref_text": "an edited transcript"})
        assert status == 200, json.dumps(edited)[:200]
        assert edited["voice"]["ingredient_name"] == "fox-voice-2"
        assert edited["voice"]["meta"]["voice"]["ref_text"] == "an edited transcript"
        status, answer = post_json(f"/api/voices/{voice['id']}/remove", {})
        assert status == 200, answer
        after = get_json(f"/api/assets/{voice['id']}")["asset"]
        assert after["ingredient_name"] is None and Path(after["path"]).is_file(), "removing must keep the clip"

        print("== transcribe action (fake runner answers audio, so the transcript stays blank)")
        status, job = post_json("/api/jobs", {"module": "voice", "action": "transcribe",
                                              "inputs": [clip["id"]]})
        assert status == 200, json.dumps(job)[:300]
        noted = wait_job(job["job"]["id"])
        assert noted["status"] == "done", noted
        text = get_json(f"/api/assets/{noted['outputs'][0]}")["asset"]
        assert text["kind"] == "text", text["kind"]

        print("== duplicate detection (Shell.submitJob's path)")
        body = {"module": "voice", "action": "speak", "model": "omnivoice", "mode": "random",
                "text": "same words twice", "language": "auto", "seed": 9, "inputs": []}
        status, first = post_json("/api/jobs", body)
        status, again = post_json("/api/jobs", body)
        assert status == 200 and again["job"].get("duplicate") is True, json.dumps(again)[:200]
        wait_job(first["job"]["id"])

        print("== the EM680 import on this temp data dir")
        server.terminate()
        server.wait(timeout=20)
        answer = subprocess.run([PY, "-I", str(ROOT / "scripts" / "import_em680_voices.py"),
                                 "--data", str(data_dir)], capture_output=True, text=True, timeout=300)
        assert answer.returncode == 0, answer.stdout + answer.stderr
        print(answer.stdout.strip())
        names = {item["name"] for item in voices_mod.list_voices()}
        assert {"mr-miyagi", "test-jp", "test-narrator", "jp-src-1", "jp-src-2"} <= names, sorted(names)
        miyagi = [item for item in voices_mod.list_voices() if item["name"] == "mr-miyagi"][0]
        assert miyagi["ref_text"] == "", f"Mr Miyagi's label must not become a transcript: {miyagi}"
        assert miyagi["duration"] > 3, miyagi
        narrator = [item for item in voices_mod.list_voices() if item["name"] == "test-narrator"][0]
        assert narrator["ref_text"].startswith("Good evening"), narrator
        again = subprocess.run([PY, "-I", str(ROOT / "scripts" / "import_em680_voices.py"),
                                "--data", str(data_dir)], capture_output=True, text=True, timeout=300)
        assert again.returncode == 0 and "imported 0" in again.stdout, again.stdout
    finally:
        if server.poll() is None:
            server.terminate()
            server.wait(timeout=20)
        shutil.rmtree(tmp, ignore_errors=True)
    print("== VOICE TEST OK")


if __name__ == "__main__":
    main()
