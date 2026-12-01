"""The shared E2E harness: a studio on fake everything, a browser driving the real UI.

Every test starts its own studio (port 8097+ free ports, temp data dir), the fake LLM, and the fake
turnaround service, clicks through the page with Playwright (system Chrome, headless), records every
pageerror and console error, and prints PASS/FAIL per step with a screenshot to /tmp/e2e on failure.
No GPU is touched: every model runs on tests/e2e/fake_media_runner.py, every one-shot worker is a
fake script in tests/e2e/fake_workers/, the turnaround app is tests/e2e/fake_turnaround.py.
Only processes this file started are stopped, by their PIDs.
"""
import base64
import io
import json
import os
import shutil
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

ROOT = Path(__file__).resolve().parents[2]
E2E = Path(__file__).resolve().parent
SHOTS = Path("/tmp/e2e")
PY = "/usr/bin/python3"
HY_PYTHON = "/home/vermont/Hunyuan3D-2/.venv/bin/python"

sys.path.insert(0, str(ROOT))


def free_port():
    """A port this test can bind: asked for, measured, handed straight back."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def assert_eq(actual, expected, note=""):
    """A comparison with a message a test line can carry."""
    if actual != expected:
        raise AssertionError(f"{note}: expected {expected!r}, got {actual!r}")


def png_bytes(width=640, height=480, tone=120):
    """A small real PNG, made with PIL."""
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (width, height), (tone, 200 - tone % 180, 90 + tone % 120))
    ImageDraw.Draw(image).ellipse([width // 6, height // 6, width * 5 // 6, height * 5 // 6],
                                  fill=(240, 230 - tone % 90, 120))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def wav_bytes(seconds=1):
    """A small real WAV: a 220 Hz tone, plain struct bytes."""
    import math
    import struct
    rate = 8000
    frames = bytearray()
    for index in range(rate * seconds):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * index / rate)))
    return (b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) +
            b"data" + struct.pack("<I", len(frames)) + frames)


def mp4_bytes(seconds=1, tone=440):
    """A small real MP4 (h264 + aac) made with ffmpeg — the scenes tests need clips, not placeholders."""
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "clip.mp4"
        subprocess.run(["/usr/bin/ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"testsrc2=size=320x240:rate=15:duration={seconds}",
                        "-f", "lavfi", "-i", f"sine=frequency={tone}:duration={seconds}",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
                       check=True, capture_output=True)
        return out.read_bytes()


MIXAMO_DIR = "/home/vermont/src/mixamo-clips"        # private clips: read-only for the tests, never copied
RIGGED_FIXTURE = "/home/vermont/Hunyuan3D-2/turnaround/out/sheet-20261111-113702/rigged/textured_pbr.glb"


def make_box(tmp, llm_port, turnaround_port, slow=False, mixamo_dir=MIXAMO_DIR):
    """box.example.toml for fake-everything: a copy of modules/ with every model on the fake runtime,
    fake one-shot workers, the fake turnaround service, the fake LLM, a temp data dir. Nothing GPU.
    mixamo_dir is what this box's /api/mixamo/* reads: the clips folder when set, and with None the
    config has none, so the same route proxies the files through the turnaround service."""
    modules_dir = tmp / "modules"
    shutil.copytree(ROOT / "modules", modules_dir)
    for manifest in modules_dir.glob("*/module.json"):
        data = json.loads(manifest.read_text())
        for model in data.get("models") or []:
            model["runtime"] = "fake"      # every model runs the fake media runner
        manifest.write_text(json.dumps(data, indent=2))
    workers_dir = tmp / "workers"
    workers_dir.mkdir()
    for name in ("obj3d_worker.py", "mv_shape_worker.py", "make_glb.py", "fake_ltx.py"):
        shutil.copy2(E2E / "fake_workers" / name, workers_dir / name)
    text = (ROOT / "tests" / "box.example.toml").read_text()
    text = text.replace('data_dir = "data"', f'data_dir = "{tmp / "data"}"', 1)
    text = text.replace('port = 8091', 'port = 8097', 1)
    text = text.replace('modules = []', f'modules_dir = "{modules_dir}"', 1)
    text = text.replace('workers_dir = "/home/vermont/ltx-studio/swap"', f'workers_dir = "{workers_dir}"', 1)
    text = text.replace('min_free_vram_mib = 8000', 'min_free_vram_mib = 1', 1)
    text = text.replace('idle_unload_seconds = 600', 'idle_unload_seconds = 0', 1)
    text = text.replace('python = "/usr/bin/python3"\nrunner = "app/tests/fake_runner.py"',
                        f'python = "{PY}"\nrunner = "{E2E / "fake_media_runner.py"}"', 1)
    text = text.replace('python = "/home/vermont/Wan2GP/.venv/bin/python"', f'python = "{PY}"', 1)
    text = text.replace('repo = "/home/vermont/Wan2GP"', f'repo = "{tmp / "repo_wangp"}"', 1)
    text = text.replace('runner = "engines/wangp/workers/wangp_runner.py"', f'runner = "{E2E / "fake_media_runner.py"}"', 1)
    text = text.replace('python = "/home/vermont/LTX-2/.venv/bin/python"',
                        f'python = "{workers_dir / "fake_ltx.py"}"', 1)
    text = text.replace('repo = "/home/vermont/LTX-2"', f'repo = "{tmp / "repo_ltx"}"', 1)
    text = text.replace('python = "/home/vermont/Hunyuan3D-2/.venv/bin/python"', f'python = "{PY}"', 1)
    text = text.replace('repo = "/home/vermont/Hunyuan3D-2"', f'repo = "{tmp / "repo_hunyuan"}"', 1)
    # Mesh thumbnails render on CPU with the one interpreter on this box that has trimesh (studio/thumbs.py).
    text = text.replace('[runtimes.fake]', f'[thumbs]\npython = "{HY_PYTHON}"\n\n[runtimes.fake]', 1)
    text = text.replace('url = "http://127.0.0.1:8090"', f'url = "http://127.0.0.1:{turnaround_port}"', 1)
    # The clip folder this box reads directly; with no mixamo_dir the studio proxies the app instead.
    text = text.replace('mixamo_dir = "/home/vermont/src/mixamo-clips"',
                        f'mixamo_dir = "{mixamo_dir}"' if mixamo_dir else '', 1)
    text = text.replace('url = "http://192.168.86.70:8900/v1/chat/completions"',
                        f'url = "http://127.0.0.1:{llm_port}/v1/chat/completions"', 1)
    for repo in ("repo_wangp", "repo_ltx", "repo_hunyuan"):
        (tmp / repo / "models" / "ltx-2.5").mkdir(parents=True, exist_ok=True)
    (tmp / "box.toml").write_text(text)
    return tmp / "box.toml"


class FakeLLM(BaseHTTPRequestHandler):
    """One OpenAI-style endpoint: streamed deltas (slowly enough for a Stop test) and a JSON song sheet."""

    REPLY = "A synthetic studio reply, written for the click-through test harness."

    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            words = self.REPLY.split(" ")
            try:
                for index, word in enumerate(words):
                    piece = word if index == 0 else f" {word}"
                    chunk = {"choices": [{"delta": {"content": piece, "reasoning": "hidden scratchpad"}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(0.35)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                # the browser stopped the chat (its Stop button): the studio closed the upstream read
                self.close_connection = True
            return
        answer = {"title": "The Fake Fox Song", "caption": "folk, female vocals, warm and unhurried",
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


def start_fake_llm(port):
    server = ThreadingHTTPServer(("127.0.0.1", port), FakeLLM)
    threading.Thread(target=server.serve_forever, daemon=True, name="fake-llm").start()
    return server


class Box:
    """One studio + its fake services on this test's own ports, stopped by the PIDs we started."""

    def __init__(self, turnaround=True, slow=False, mixamo=20, mixamo_dir=MIXAMO_DIR, analyze_delay=0):
        self.tmp = Path(tempfile.mkdtemp(prefix="studio-e2e-"))
        self.llm_port = free_port()
        self.turnaround_port = free_port()
        self.port = free_port()
        self.slow = slow
        self.use_turnaround = turnaround
        self.mixamo = mixamo                     # how many real clips the fake library exposes (0 = all)
        self.mixamo_dir = mixamo_dir             # None: the box proxies /api/mixamo through the app
        self.analyze_delay = analyze_delay       # seconds the app's picture read takes (a slow-autodetect test)
        self.config = make_box(self.tmp, self.llm_port, self.turnaround_port, slow, mixamo_dir)
        self.base = f"http://127.0.0.1:{self.port}"
        self.procs = []
        self.log_path = self.tmp / "server.log"

    def start(self):
        self.llm = start_fake_llm(self.llm_port)
        if self.use_turnaround:
            log = open(self.tmp / "turnaround.log", "wb")
            proc = subprocess.Popen([PY, "-I", str(E2E / "fake_turnaround.py"), "--port", str(self.turnaround_port),
                                     "--work", str(self.tmp / "turnaround"), "--mixamo", MIXAMO_DIR,
                                     "--mixamo-limit", str(self.mixamo), "--rigged", RIGGED_FIXTURE,
                                     "--analyze-delay", str(self.analyze_delay)],
                                    stdout=log, stderr=subprocess.STDOUT)
            self.procs.append((proc, log))
            self.await_http(f"http://127.0.0.1:{self.turnaround_port}/", 15)
        env = {}
        if self.slow:
            env["STUDIO_FAKE_SLOW"] = "3"
        log = open(self.log_path, "wb")
        proc = subprocess.Popen([PY, "-m", "studio.server", "--config", str(self.config),
                                 "--host", "127.0.0.1", "--port", str(self.port)],
                                cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                                env={**os.environ, **env})
        self.procs.append((proc, log))
        self.await_http(f"{self.base}/api/box", 30)
        return self

    def await_http(self, url, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=3) as response:
                    if response.status < 500:
                        return
            except Exception:
                time.sleep(0.25)
        raise SystemExit(f"service never answered: {url}\n{self.server_log()}")

    def server_log(self):
        try:
            return self.log_path.read_text(errors="replace")[-3000:]
        except OSError:
            return "(no server log)"

    def api(self, path, payload=None, method=None, raw=None, headers=None):
        """A plain call to this box's API (the tests verify page state through the UI; this checks it too)."""
        data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers=headers or ({"Content-Type": "application/json"} if payload else {}))
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            note = error.read().decode("utf-8", "replace")[:300]
            raise SystemExit(f"{method or ('POST' if payload else 'GET')} {path} -> {error.code}: {note}")

    def upload(self, name, data):
        return self.api("/api/upload", method="POST", raw=data,
                        headers={"X-Filename": name, "Content-Type": "application/octet-stream"})["asset"]

    def newest_job(self, not_id=None, seconds=40):
        """The newest job's id, once it is not `not_id` (the UI submit is async: the POST lands a moment after the click)."""
        deadline = time.time() + seconds
        while time.time() < deadline:
            jobs = self.api("/api/jobs?limit=10")["jobs"]
            if jobs and jobs[0]["id"] != not_id:
                return jobs[0]["id"]
            time.sleep(0.3)
        raise SystemExit(f"no job newer than {not_id} showed up\n{self.server_log()}")

    def wait_job(self, job_id, seconds=90, want=("done",)):
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.api(f"/api/jobs/{job_id}")["job"]
            if job["status"] in want:
                return job
            time.sleep(0.4)
        raise SystemExit(f"job {job_id} never reached {want}: {job['status']} {job.get('error')}\n{self.server_log()}")

    def stop(self):
        for proc, log in self.procs:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            log.close()
        self.llm.shutdown()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Harness:
    """A Playwright page on this box: named steps, PASS/FAIL lines, screenshots on failure, zero JS errors."""

    def __init__(self, box, name):
        self.box = box
        self.name = name
        self.errors = []
        self.steps = []
        self.failed = False
        self.allow_404 = []     # URLs a test deliberately asks for and expects to 404
        SHOTS.mkdir(parents=True, exist_ok=True)
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        # SwiftShader so the mesh viewer's WebGL works in a headless browser with no GPU here.
        self.browser = self._pw.chromium.launch(channel="chrome", headless=True, args=[
            "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        self.context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.context.set_default_timeout(45000)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: self.errors.append(f"pageerror: {error}"))
        self.page.on("console", self._on_console)

    def _on_console(self, message):
        if message.type != "error":
            return
        # a failed resource reports "Failed to load resource: … 404" with the URL only in location(),
        # so the filter has to look there — filtering on message.text alone never matched, and the
        # browser's own /favicon.ico request (we ship none) failed every single test run.
        location = message.location
        if callable(location):
            location = location()
        url = (location or {}).get("url") or ""
        text = f"console: {message.text}{' ' + url if url else ''}"
        if "/favicon.ico" in url:
            return
        # A test that deliberately asks the page for something that isn't there (a deep link to a deleted
        # job) makes the browser log a 404: allowed by name, so the rule stays "no unexpected errors".
        for needle in self.allow_404:
            if needle in url:
                return
        self.errors.append(text)

    # ---- steps ----

    def step(self, title, action):
        """Run one named step; print PASS/FAIL, screenshot the page on failure, keep the test going."""
        try:
            action()
            self.steps.append((title, "PASS"))
            print(f"PASS  {title}", flush=True)
        except Exception as error:
            self.failed = True
            self.steps.append((title, "FAIL"))
            shot = SHOTS / f"{self.name}-{len(self.steps)}.png"
            try:
                self.page.screenshot(path=str(shot), full_page=True)
            except Exception:
                shot = None
            extra = f"\n      screenshot: {shot}" if shot else ""
            print(f"FAIL  {title}\n      {type(error).__name__}: {str(error)[:400]}{extra}", flush=True)

    def finish(self):
        print(f"== {self.name}: {sum(1 for _, r in self.steps if r == 'PASS')}/{len(self.steps)} steps passed",
              flush=True)
        if self.errors:
            self.failed = True
            print("== page errors (a clean page must have none):", flush=True)
            for item in self.errors[:12]:
                print(f"   {item[:300]}", flush=True)
        code = 1 if self.failed else 0
        self.close()
        print(f"== {self.name}: {'FAIL' if self.failed else 'PASS'}", flush=True)
        return code

    def close(self):
        """Free the browser and the Playwright loop. A test that opens a second box in the same process must
        close its first harness first: starting a second Sync API while the first loop is still running
        raises "Playwright Sync API inside the asyncio loop"."""
        for attr in ("context", "browser"):
            target = getattr(self, attr, None)
            try:
                if target is not None:
                    target.close()
            except Exception:
                pass
        pw = getattr(self, "_pw", None)
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass
            self._pw = None

    # ---- UI helpers ----

    def goto(self, hash=""):
        self.page.goto(f"{self.box.base}/{hash}")
        self.page.wait_for_selector("#nav-modules .nav-link", timeout=20000)

    def nav(self, module):
        """Open a module panel (a fresh page at its hash), and wait for its form to mount."""
        self.page.goto(f"{self.box.base}/#m/{module}")
        self.page.wait_for_selector("#nav-modules .nav-link", timeout=30000)
        self.page.wait_for_selector(".view button.primary", timeout=30000)

    def primary(self, text):
        return self.page.locator(f"button.primary:has-text('{text}')").first

    def submit(self, text):
        """The form's own primary button. Mode tabs carry class primary too and sit above the form
        ('Animate' vs the 'Animate a picture' tab), so the submit is the LAST button with that label."""
        return self.page.locator(f"button.primary:has-text('{text}')").last

    def button(self, text):
        return self.page.locator(f"button:has-text('{text}')").last

    def tab(self, text):
        return self.page.locator(f"button[aria-pressed]:has-text('{text}')").first

    def field(self, placeholder):
        return self.page.locator(f"[placeholder='{placeholder}']")

    def type(self, placeholder, text):
        target = self.field(placeholder)
        target.click()
        target.fill(text)

    def pick_option(self, label):
        """Choose an option in the first select that offers it (the form's model/shape/length selects)."""
        selects = self.page.locator("select")
        count = selects.count()
        for index in range(count):
            select = selects.nth(index)
            options = select.locator("option")
            for each in range(options.count()):
                if options.nth(each).inner_text().strip() == label:
                    select.select_option(label)
                    return True
        raise LookupError(f"no select offers the option {label!r}")

    def count_requests(self, path):
        """Count POSTs to an API path from the page (the intent call test)."""
        self.intent_hits = getattr(self, "intent_hits", {})
        return self.intent_hits.get(path, 0)

    def watch(self, path):
        def note(request):
            if request.url.endswith(path) and request.method == "POST":
                self.intent_hits[path] = self.intent_hits.get(path, 0) + 1
        self.intent_hits = getattr(self, "intent_hits", {})
        self.page.on("request", note)

    def click_job_row(self, job_id):
        self.page.locator(f".job[title='{job_id}']").click()
        self.page.wait_for_selector("#job-panel:not([hidden])", timeout=15000)

    def open_panel(self, job_id):
        self.goto(f"#job/{job_id}")
        self.page.wait_for_selector("#job-panel:not([hidden])", timeout=15000)

    def drop_file(self, name, data):
        """The library's drag-and-drop, dispatched the way a real drop lands (DataTransfer with the file)."""
        self.page.evaluate("""async ([name, b64]) => {
            const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
            const file = new File([bytes], name, { type: 'application/octet-stream' });
            const carrier = new DataTransfer();
            carrier.items.add(file);
            const target = document.querySelector('main#workspace') || document.body;
            target.dispatchEvent(new DragEvent('drop', { dataTransfer: carrier, bubbles: true, cancelable: true }));
        }""", [name, base64.b64encode(data).decode()])

    def toast_text(self, timeout=15000):
        self.page.wait_for_selector("#toast .message", timeout=timeout)
        return self.page.locator("#toast .message").last.inner_text()

    def pick_modal_pick(self, kind, nth=0):
        """Shell.pick(kind): the library picker modal — click its nth tile."""
        self.page.wait_for_selector(".modal-back .grid", timeout=15000)
        self.page.locator(".modal-back .grid .thumb").nth(nth).click()
        self.page.wait_for_selector(".modal-back", state="detached", timeout=15000)

    def body_text(self):
        return self.page.evaluate("() => document.body.innerText")

    def scan_no_null(self, where):
        """Rule 11: no literal null/undefined printed anywhere on the page."""
        text = self.body_text()
        for word in ("null", "undefined"):
            for line in text.splitlines():
                stripped = line.strip()
                if stripped == word or stripped.endswith(f" {word}") or stripped.startswith(f"{word} ") \
                        or f"/{word}" in stripped or f" {word} " in stripped:
                    raise AssertionError(f"the page shows a literal {word!r} in {where}: {stripped[:120]!r}")
