#!/usr/bin/env python3
"""T5 test: a one-shot GPU job (studio/oneshot.py) against a fake LTX pipeline, with the residency manager live.

The video module is box.example.toml's real module; only [runtimes.ltx] is pointed at a script that prints
the distilled pipeline's own stage lines and tqdm fractions and then writes an .mp4. Nothing touches a GPU.
Checked: the log drives the job's stage and progress, the GPU was freed for the command (the resident fake
model was unloaded, timed), /api/models shows the job as the GPU's owner, an intent during the run is
recorded but not loaded — and gets its load once the queue drains. Servers are stopped by the PIDs here.

Run from the repo root:  python3 tests/oneshot_test.py
"""
import json
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROMPT = "a paper boat crossing a rainy street at dusk"
VIDEO_MODEL = "ltx-2.5-distilled"
IDLE_MODEL = "z_image_twinflow_turbo"   # the image module's model, on the same fake runner as demo
TIMEOUT = 120.0

FAKE_LTX = '''#!/usr/bin/python3 -I
"""The distilled LTX pipeline's log, faked with sleeps: the stage lines and tqdm bars studio/oneshot.py reads,
then the --output-path file. No models, no GPU: the log's timing is the whole point."""
import sys
import time


def main():
    argv = sys.argv[1:]
    out = argv[argv.index("--output-path") + 1] if "--output-path" in argv else "video.mp4"
    print("prompt_encoder: gemma4-12b-with-proj-ltx-2.5-bf16", flush=True)
    time.sleep(2.1)
    print("Running denoising loop", flush=True)
    print("  0%|          | 0/10 [00:00<?, ?it/s]", flush=True)
    time.sleep(2.1)
    print(" 30%|███       | 3/10 [00:03<00:07, 1.05s/it]", flush=True)
    time.sleep(2.1)
    print(" 60%|██████    | 6/10 [00:06<00:04, 1.02s/it]", flush=True)
    time.sleep(2.1)
    print("video_upsampler: x2 spatial", flush=True)
    time.sleep(2.1)
    print("video_decoder + audio_decoder", flush=True)
    time.sleep(2.1)
    print(f"Video saved to {out}", flush=True)
    with open(out, "wb") as target:
        target.write(b"\\x00\\x00\\x00 ftypmp42 fake clip for the one-shot test")


main()
'''


def free_port():
    """A port this test can bind: asked for, measured, handed straight back."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def make_config(tmp):
    """box.example.toml with a temp data dir, fake runners for wangp, and LTX pointed at the fake pipeline script."""
    text = (ROOT / "tests" / "box.example.toml").read_text()
    text = text.replace('data_dir = "data"', f'data_dir = "{tmp / "data"}"', 1)
    text = text.replace('python = "/home/vermont/Wan2GP/.venv/bin/python"', 'python = "/usr/bin/python3"', 1)
    text = text.replace('runner = "engines/wangp/workers/wangp_runner.py"', 'runner = "app/tests/fake_runner.py"', 1)
    text = text.replace('python = "/home/vermont/LTX-2/.venv/bin/python"', f'python = "{tmp / "fake_ltx.py"}"', 1)
    text = text.replace('repo = "/home/vermont/LTX-2"', f'repo = "{tmp / "ltxrepo"}"', 1)
    (tmp / "box.toml").write_text(text)
    return tmp / "box.toml"


def unwrap(error):
    """A 4xx/5xx from the server comes with the reason in its body; show that, not just the status."""
    try:
        return f"{error.code} {error.read().decode('utf-8', 'replace')}"
    except Exception:
        return str(error)


def get(path, port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=20) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise SystemExit(f"GET {path} -> {unwrap(error)}")


def post(path, port, payload):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        raise SystemExit(f"POST {path} -> {unwrap(error)}")


def models(port):
    return get("/api/models", port)


def counts(stats, model, key):
    entry = stats["models"].get(model) or {}
    return (entry.get("transitions") or {}).get(key, {}).get("count", 0)


def state(stats, model):
    return ((stats["models"].get(model) or {}).get("state")) or None


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-t5-"))
    (tmp / "fake_ltx.py").write_text(FAKE_LTX)
    (tmp / "fake_ltx.py").chmod((tmp / "fake_ltx.py").stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    (tmp / "ltxrepo" / "models" / "ltx-2.5").mkdir(parents=True)
    port = free_port()
    config = make_config(tmp)
    log_path = tmp / "server.log"
    server = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(config),
                              "--host", "127.0.0.1", "--port", str(port)],
                              cwd=str(ROOT), stdout=open(log_path, "wb"), stderr=subprocess.STDOUT)
    failed = None
    try:
        box = None
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                box = get("/api/box", port)
                break
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.3)
        if box is None:
            raise SystemExit(f"the studio server never answered; see {log_path}")
        listed = [module["id"] for module in box["modules"]]
        print(f"== box {box['name']} backend={box['probe']['backend']} modules={listed}")
        if "video" not in listed:
            raise SystemExit("the video module isn't listed, so the test has nothing to run")

        # 1) a resident model on intent: the GPU has somebody in it before the one-shot job starts
        print(f"== intent demo -> {post('/api/intent', port, {'module': 'demo'})['state']}")
        deadline = time.time() + 30
        while state(models(port), "demo-model") != "vram":
            if time.time() > deadline:
                raise SystemExit("demo-model never reached VRAM on intent")
            time.sleep(0.3)
        before = models(port)
        print(f"== demo-model in VRAM ({counts(before, 'demo-model', 'disk->vram')} load); "
              f"exclusive={before['exclusive']}")
        if before["exclusive"] is not None:
            raise SystemExit("the GPU said it was busy before any job ran")

        # 2) the one-shot job: watch its stage/progress, the GPU handover, and the intent refusal, all while it runs
        job = post("/api/jobs", port, {"module": "video", "action": "generate", "prompt": PROMPT,
                                       "shape": "Landscape 16:9", "length": "3 s",
                                       "quality": "Standard", "seed": 5, "enhance": False})["job"]
        seen, exclusive_seen, unloaded, refused = [], None, None, None
        started = time.time()
        while True:
            current = get(f"/api/jobs/{job['id']}", port)["job"]
            snapshot = models(port)
            if current["status"] == "running":
                seen.append((current.get("stage"), round(float(current.get("progress") or 0), 3)))
                if exclusive_seen is None:
                    exclusive_seen = snapshot["exclusive"]
                if state(snapshot, "demo-model") == "ram":
                    unloaded = unloaded or snapshot
                if refused is None:  # mid-run: the image module's model is on disk, the GPU belongs to the job
                    answer = post("/api/intent", port, {"module": "image"})["state"]
                    refused = (answer, state(snapshot, IDLE_MODEL), counts(snapshot, IDLE_MODEL, "disk->vram"))
            if current["status"] in ("done", "failed"):
                break
            if time.time() - started > TIMEOUT:
                raise SystemExit(f"job {job['id']} never finished; see {log_path}")
            time.sleep(0.15)
        if current["status"] != "done":
            raise SystemExit(f"job {job['id']} failed: {current['error']}\n--- job log ---\n{tail(tmp, job['id'])}")

        stages = [stage for stage, _ in seen if stage]
        print(f"== {len(seen)} poll(s); stages seen: {stages}")
        print(f"== progress seen: {[fraction for _, fraction in seen]}")
        want = ("encode", "draft", "upscale", "decode", "save")
        order = []
        for stage in stages:
            head = stage.split(" ")[0]
            if head in want and (not order or order[-1] != head):
                order.append(head)
        expected = ["encode", "draft", "upscale", "decode"]  # "save" lands the instant before the job is done
        at = [want.index(stage) for stage in order]
        if order[:4] != expected or at != sorted(at) or len(set(at)) != len(at):
            raise SystemExit(f"the log's stages didn't walk the pipeline in order: {order}")
        fractions = [fraction for stage, fraction in seen if "/" in (stage or "")]
        if not any(fraction >= 0.3 for fraction in fractions):
            raise SystemExit(f"the tqdm fractions never reached the job's progress: {fractions}")
        if not any("3/10" in (stage or "") for stage in stages):
            raise SystemExit(f"the '3/10' bar never showed up as a stage detail: {stages}")

        # 3) the GPU handover: the job owned it, and the resident model was unloaded to make room
        print(f"== exclusive during the run: {exclusive_seen}")
        if not exclusive_seen or exclusive_seen.get("label") != VIDEO_MODEL:
            raise SystemExit(f"/api/models never showed the one-shot job owning the GPU: {exclusive_seen}")
        if unloaded is None:
            raise SystemExit("the resident demo-model was never unloaded for the one-shot job")
        print(f"== demo-model freed to {state(unloaded, 'demo-model')} "
              f"({counts(unloaded, 'demo-model', 'vram->ram')} vram->ram row)")
        if counts(unloaded, "demo-model", "vram->ram") < 1:
            raise SystemExit("freeing the GPU for the job was not timed")
        if counts(models(port), VIDEO_MODEL, "oneshot->done") != 1:
            raise SystemExit("the one-shot run is not in the timings as oneshot->done")
        timing = counts(models(port), VIDEO_MODEL, "oneshot->done")
        seconds = models(port)["models"][VIDEO_MODEL]["transitions"]["oneshot->done"]["median_seconds"]
        print(f"== timings: {VIDEO_MODEL} oneshot->done x{timing} = {seconds}s")
        if seconds <= 0:
            raise SystemExit("the oneshot->done row recorded no seconds")
        if models(port)["exclusive"] is not None:
            raise SystemExit("the GPU is still marked busy after the job finished")

        # 4) intent during exclusive(): recorded, not loaded — and loaded once the queue drained
        answer, state_during, loads_during = refused
        print(f"== intent during the job: state={answer} model={state_during} disk->vram rows={loads_during}")
        if answer == "loading" or loads_during:
            raise SystemExit("an intent loaded a model while a one-shot job owned the GPU")
        deadline = time.time() + 40
        while state(models(port), IDLE_MODEL) != "vram":
            if time.time() > deadline:
                raise SystemExit(f"the intent recorded during the job was never picked up (model "
                                 f"{state(models(port), IDLE_MODEL)})")
            time.sleep(0.3)
        print(f"== after the queue drained: {IDLE_MODEL} {state(models(port), IDLE_MODEL)} "
              f"({counts(models(port), IDLE_MODEL, 'disk->vram')} load)")

        # 5) the asset, and the command as it ran (the log is the receipt)
        asset = get(f"/api/assets/{current['outputs'][0]}", port)["asset"]
        print(f"== asset {asset['id']} kind={asset['kind']} size={asset['meta'].get('size')} "
              f"seed={asset['meta'].get('seed_used')} enhanced={asset['meta'].get('enhanced')}")
        if asset["kind"] != "video" or asset["meta"].get("model") != VIDEO_MODEL:
            raise SystemExit("the one-shot job's output is not the video asset it promised")
        if not Path(asset["path"]).is_file():
            raise SystemExit("the video asset's file isn't on disk")
        logged = tail(tmp, job["id"])
        if "$ " not in logged or "Running denoising loop" not in logged or "Video saved" not in logged:
            raise SystemExit("the job log lost the command or the pipeline's own lines")
        command = [line for line in logged.splitlines() if line.startswith("$ ")][0][2:]
        print(f"== ran: {command[:150]}...")
        if "--num-frames 73" not in command or f"--prompt {PROMPT}" not in command:
            raise SystemExit("the command that ran lost the length or the prompt")

        print("== ONESHOT TEST OK")
    except BaseException as error:
        failed = error
        print(f"== FAILED: {type(error).__name__}: {error}")
        print("--- server log ---")
        print(log_path.read_text()[-3000:])
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        subprocess.run(["rm", "-rf", str(tmp)], check=False)
    if failed:
        raise SystemExit(1)


def tail(tmp, job_id, size=3000):
    """The job's own log (data/jobs/<id>/job.log) for the failure messages."""
    try:
        return (tmp / "data" / "jobs" / str(job_id) / "job.log").read_text(errors="replace")[-size:]
    except OSError:
        return "(no job log)"


if __name__ == "__main__":
    main()
