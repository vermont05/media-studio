#!/usr/bin/env python3
"""T4 test: the image module on a fake runtime, the text asset route, and /api/chat on a fake model.

The box.toml is the real box.example.toml with only data_dir, [runtimes.wangp] (pointed at the fake
runner) and [llm] (pointed at the fake model below) changed, so the example config is exercised too.
Nothing here touches a GPU, and both servers are killed by the PIDs/objects this file started.
"""
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROMPT = "a red fox in a snowy courtyard at dusk"
TIMEOUT = 90.0


def free_port():
    """A port this test can bind: asked for, measured, handed straight back."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def make_config(tmp, chat_port):
    """box.example.toml with a temp data dir, the wangp runtime running the fake runner, and a fake [llm]."""
    text = (ROOT / "tests" / "box.example.toml").read_text()
    text = text.replace('data_dir = "data"', f'data_dir = "{tmp / "data"}"', 1)
    text = text.replace('python = "/home/vermont/Wan2GP/.venv/bin/python"', 'python = "/usr/bin/python3"', 1)
    text = text.replace('runner = "engines/wangp/workers/wangp_runner.py"', 'runner = "app/tests/fake_runner.py"', 1)
    text = text.replace('url = "http://192.168.86.70:8900/v1/chat/completions"',
                        f'url = "http://127.0.0.1:{chat_port}/v1/chat/completions"', 1)
    (tmp / "box.toml").write_text(text)
    return tmp / "box.toml"


# ---------------------------------------------------------------- the fake model

class FakeModel(BaseHTTPRequestHandler):
    """One OpenAI-style endpoint: streamed deltas for chat, a JSON object for complete_json."""

    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("Hello", " from", " the fake model."):
                chunk = {"choices": [{"delta": {"content": piece, "reasoning": "hidden scratchpad"}}]}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                time.sleep(0.02)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        answer = {"title": "Fake fox song", "caption": "folk, female vocals, warm",
                  "lyrics": "[Verse]\na red fox in the snow\n[Chorus]\ndusk on the courtyard",
                  "bpm": 92, "keyscale": "A minor"}
        payload = {"choices": [{"message": {"role": "assistant",
                                            "content": "Here you go:\n" + json.dumps(answer)}}]}
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_fake_model(port):
    """The fake model server on its own thread, so the test can shut it down exactly."""
    server = ThreadingHTTPServer(("127.0.0.1", port), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True, name="fake-model").start()
    return server


# ---------------------------------------------------------------- tiny helpers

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


def await_job(port, payload, want):
    """Submit a job, wait for it, and require exactly `want` assets back."""
    job = post("/api/jobs", port, payload)["job"]
    deadline = time.time() + TIMEOUT
    while True:
        current = get(f"/api/jobs/{job['id']}", port)["job"]
        if current["status"] in ("done", "failed"):
            break
        if time.time() > deadline:
            raise SystemExit(f"job {job['id']} never finished")
        time.sleep(0.5)
    if current["status"] != "done":
        raise SystemExit(f"job {job['id']} failed: {current['error']}")
    if len(current["outputs"]) != want:
        raise SystemExit(f"job {job['id']}: expected {want} asset(s), got {len(current['outputs'])}")
    print(f"== {payload['module']}/{payload['action']} done: {len(current['outputs'])} asset(s)")
    return current


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-t4-"))
    studio_port, model_port = free_port(), free_port()
    config = make_config(tmp, model_port)
    model = start_fake_model(model_port)
    log_path = tmp / "server.log"
    server = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(config),
                               "--host", "127.0.0.1", "--port", str(studio_port)],
                              cwd=str(ROOT), stdout=open(log_path, "wb"), stderr=subprocess.STDOUT)
    failed = None
    try:
        box = None
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                box = get("/api/box", studio_port)
                break
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.3)
        if box is None:
            raise SystemExit(f"the studio server never answered; see {log_path}")
        print(f"== box {box['name']} backend={box['probe']['backend']} modules={[m['id'] for m in box['modules']]}")

        # 1) the image module, count 2, on a fake runtime: two assets with prompt + params
        job = post("/api/jobs", studio_port, {"module": "image", "action": "generate", "prompt": PROMPT,
                                              "model": "z_image_twinflow_turbo", "shape": "Landscape",
                                              "count": 2, "seed": 7})["job"]
        print(f"== job {job['id']} {job['status']}")
        deadline = time.time() + TIMEOUT
        while True:
            current = get(f"/api/jobs/{job['id']}", studio_port)["job"]
            if current["status"] in ("done", "failed"):
                break
            if time.time() > deadline:
                raise SystemExit("the job never finished")
            time.sleep(0.5)
        if current["status"] != "done":
            raise SystemExit(f"the job failed: {current['error']}")
        outputs = current["outputs"]
        print(f"== job done: {len(outputs)} asset(s)")
        if len(outputs) != 2:
            raise SystemExit(f"expected 2 assets, got {len(outputs)}")
        for asset_id in outputs:
            asset = get(f"/api/assets/{asset_id}", studio_port)["asset"]
            params = asset["params"]
            print(f"== asset {asset['id']} kind={asset['kind']} prompt={asset['prompt'][:30]!r} "
                  f"model={params.get('model')} count={params.get('count')} shape={params.get('shape')}")
            if asset["kind"] != "image" or asset["prompt"] != PROMPT:
                raise SystemExit("the image asset lost its kind or prompt")
            if params.get("count") != 2 or params.get("model") != "z_image_twinflow_turbo":
                raise SystemExit("the image asset's params lost the form (Reuse would refill the wrong thing)")

        # 2) the music module: two takes of one song sheet, the fake model writing the sheet
        music = await_job(studio_port, {"module": "music", "action": "song",
                                        "idea": "a folk song about a red fox at dusk", "length": "30 s",
                                        "instrumental": False, "seed": 5}, 2)
        sheets, takes = set(), []
        for asset_id in music["outputs"]:
            asset = get(f"/api/assets/{asset_id}", studio_port)["asset"]
            song = asset["meta"].get("song") or {}
            takes.append(asset["meta"].get("take"))
            sheets.add(song.get("title"))
            print(f"== music asset {asset['kind']} take={asset['meta'].get('take')} title={song.get('title')!r} "
                  f"bpm={song.get('bpm')} params.idea={str(asset['params'].get('idea'))[:24]!r}")
            if asset["kind"] != "audio" or not song.get("title") or not asset["prompt"]:
                raise SystemExit("the song asset lost its kind, sheet or lyrics")
            if asset["params"].get("idea") is None:
                raise SystemExit("the song asset lost its Reuse params")
        if takes != [1, 2] or len(sheets) != 1:
            raise SystemExit(f"the two takes are not one song sheet: takes={takes} titles={sheets}")

        # 3) the voice module: one spoken line from OmniVoice (the module's default model)
        voice = await_job(studio_port, {"module": "voice", "action": "speak",
                                        "text": "Hello there, I am the voice module.", "model": "omnivoice",
                                        "mode": "design", "instruct": ["female", "low pitch"],
                                        "language": "auto", "seed": 3}, 1)
        asset = get(f"/api/assets/{voice['outputs'][0]}", studio_port)["asset"]
        print(f"== voice asset {asset['kind']} model={asset['meta'].get('model')} "
              f"prompt={asset['prompt'][:24]!r} mode={asset['params'].get('mode')}")
        if asset["kind"] != "audio" or asset["meta"].get("model") != "omnivoice":
            raise SystemExit("the spoken asset is not an OmniVoice audio asset")

        # 4) chat is not a job: the queue says so plainly
        refused = None
        try:
            post("/api/jobs", studio_port, {"module": "chat", "action": "talk",
                                            "messages": [{"role": "user", "content": "hi"}]})
        except SystemExit as note:      # post() turns a 4xx into SystemExit with the server's reason
            refused = str(note)
        except urllib.error.HTTPError as error:
            refused = unwrap(error)
        if refused is None:
            raise SystemExit("the chat module accepted a job, but chat is not a queue job")
        print(f"== chat job refused: {refused}")

        # 5) the chat route: SSE deltas, reasoning fields skipped, then done
        request = urllib.request.Request(f"http://127.0.0.1:{studio_port}/api/chat",
                                         data=json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode(),
                                         headers={"Content-Type": "application/json"})
        text, done, scratchpad = "", False, False
        try:
            response = urllib.request.urlopen(request, timeout=30)
        except urllib.error.HTTPError as error:
            raise SystemExit(f"POST /api/chat -> {unwrap(error)}")
        with response:
            for line in response:
                line = line.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = json.loads(line[5:].strip())
                if payload.get("delta"):
                    text += payload["delta"]
                if payload.get("done"):
                    done = True
        print(f"== chat: {text!r} done={done}")
        if text != "Hello from the fake model." or not done:
            raise SystemExit("the chat stream is wrong")
        if "scratchpad" in text:
            raise SystemExit("reasoning text leaked into the answer")

        # 6) the text asset route (a chat reply saved as text)
        asset = post("/api/assets/text", studio_port, {"text": "A saved reply.\nSecond line.", "prompt": "hi"})["asset"]
        saved = get(f"/api/assets/{asset['id']}", studio_port)["asset"]
        print(f"== text asset {saved['id']} kind={saved['kind']}")
        if saved["kind"] != "text":
            raise SystemExit("the saved reply is not a text asset")

        # 7) dismissed variants stay out of the library by default
        first = get(f"/api/assets/{outputs[0]}", studio_port)["asset"]
        post(f"/api/assets/{outputs[0]}", studio_port, {"tags": ["dismissed"]})
        listed = [item["id"] for item in get("/api/assets?kind=image&limit=60", studio_port)["assets"]]
        shown = [item["id"] for item in get("/api/assets?kind=image&limit=60&dismissed=1", studio_port)["assets"]]
        print(f"== dismissed: in library by default={outputs[0] in listed}, with dismissed=1={outputs[0] in shown}")
        if outputs[0] in listed or outputs[0] not in shown:
            raise SystemExit("dismissed variants are not hidden by default")
        post(f"/api/assets/{outputs[0]}", studio_port, {"tags": first["tags"]})

        print("== MODULES TEST OK")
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
        model.shutdown()
        subprocess.run(["rm", "-rf", str(tmp)], check=False)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
