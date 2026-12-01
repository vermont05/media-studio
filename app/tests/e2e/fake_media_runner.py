#!/usr/bin/python3 -I
"""The runner protocol (runtimes/protocol.md) faked with sleeps AND real small output files, no GPU.

tests/e2e uses this as every module's "fake" runtime, so a click-through test sees real assets:
settings with image_mode (the image module) writes PNGs via PIL, settings with duration_seconds
(music, voice) writes WAVs, anything else writes a .txt like app/tests/fake_runner.py does.
Timings are short (load 0.3 s, run 1.2 s); STUDIO_FAKE_SLOW multiplies every sleep for the job-panel
test that needs to watch a job run. Cancel is handled in the reader thread, exactly like fake_runner.
"""
import json
import math
import os
import struct
import sys
import time

LOAD = 0.3
RUN = 1.2
RUN_STEPS = 3
UNLOAD = 0.15
SLOW = float(os.environ.get("STUDIO_FAKE_SLOW") or 1.0)


class Runner:
    def __init__(self):
        self.model = None
        self.state = "disk"
        self._cancel = False

    def emit(self, event):
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()

    def sleep(self, seconds):
        left = seconds * SLOW
        while left > 0:
            if self._cancel:
                return False
            step = min(0.05, left)
            time.sleep(step)
            left -= step
        return True

    def load(self, request):
        rid, model = request.get("id"), request.get("model")
        if self.state == "vram" and self.model == model:
            self.emit({"id": rid, "event": "done", "vram_mib": 4096, "ram_mib": 8192})
            return
        from_ram = self.state == "ram" and self.model == model
        self.emit({"id": rid, "event": "progress", "stage": "read files", "fraction": 0.6 if from_ram else 0.1})
        if not self.sleep(0.15 if from_ram else LOAD):
            self.emit({"id": rid, "event": "error", "message": "cancelled"})
            return
        self.state, self.model = "vram", model
        self.emit({"id": rid, "event": "done", "vram_mib": 4096, "ram_mib": 8192})

    def unload(self, request):
        if not self.sleep(UNLOAD):
            self.emit({"id": request.get("id"), "event": "error", "message": "cancelled"})
            return
        if self.state == "vram":
            self.state = "ram"
        self.emit({"id": request.get("id"), "event": "done", "vram_mib": 0, "ram_mib": 8192})

    def evict(self, request):
        self.model, self.state = None, "disk"
        self.emit({"id": request.get("id"), "event": "done", "vram_mib": 0, "ram_mib": 0})

    def defaults(self, request):
        self.emit({"id": request.get("id"), "event": "done", "settings": {}})

    def status(self, request):
        self.emit({"id": request.get("id"), "event": "done",
                   "model": self.model if self.state != "disk" else None, "state": self.state})

    def run(self, request):
        rid, settings = request.get("id"), request.get("settings") or {}
        out_dir = request.get("out_dir") or "."
        for step in range(RUN_STEPS):
            self.emit({"id": rid, "event": "progress", "stage": f"step {step + 1}",
                       "fraction": (step + 1) / (RUN_STEPS + 1)})
            if not self.sleep(RUN / RUN_STEPS):
                self.emit({"id": rid, "event": "error", "message": "cancelled"})
                return
        stamp = time.strftime("%H%M%S")
        count = max(1, int(settings.get("batch_size") or 1))
        paths = []
        for index in range(count):
            stem = f"fake-{stamp}-{rid}-{index}"
            if "image_mode" in settings:
                paths.append(write_png(out_dir, stem, str(settings.get("resolution") or "1024x1024"),
                                       str(settings.get("prompt") or "")))
            elif "duration_seconds" in settings:
                paths.append(write_wav(out_dir, stem))
            else:
                path = os.path.join(out_dir, f"{stem}.txt")
                with open(path, "w") as target:
                    target.write(f"model={request.get('model')} prompt={settings.get('prompt', '')}\n")
                paths.append(path)
        self.emit({"id": rid, "event": "done", "files": paths})


def write_png(out_dir, stem, resolution, prompt):
    """A small real PNG (the prompt's colors, so two variants look different) via PIL."""
    width, height = 320, 320
    try:
        wide, tall = resolution.lower().split("x")
        width, height = int(wide) // 4, int(tall) // 4   # the fake is small, the proportions match
    except (ValueError, AttributeError):
        pass
    from PIL import Image, ImageDraw
    hue = sum(ord(char) for char in prompt) % 360
    image = Image.new("RGB", (max(64, width), max(64, height)))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, image.width - 1, image.height - 1], fill=(40 + hue % 180, 60 + hue % 120, 200 - hue % 150))
    draw.ellipse([image.width // 6, image.height // 6, image.width * 5 // 6, image.height * 5 // 6],
                 fill=(230 - hue % 90, 210, 120 + hue % 100))
    path = os.path.join(out_dir, f"{stem}.png")
    image.save(path)
    return path


def write_wav(out_dir, stem):
    """A small real WAV: a two-second 220 Hz tone, written with struct (no audio library needed)."""
    rate, seconds = 8000, 2
    frames = bytearray()
    for index in range(rate * seconds):
        frames += struct.pack("<h", int(9000 * math.sin(2 * math.pi * 220 * index / rate)))
    body = b"RIFF" + struct.pack("<I", 36 + len(frames)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(frames)) + frames
    path = os.path.join(out_dir, f"{stem}.wav")
    with open(path, "wb") as target:
        target.write(body)
    return path


def main():
    import queue
    import threading
    runner = Runner()
    inbox = queue.Queue()

    def reader():
        for line in sys.stdin:
            text = line.strip()
            if text.startswith("{"):
                try:
                    incoming = json.loads(text)
                except ValueError:
                    incoming = None
                if incoming and incoming.get("op") == "cancel":
                    runner._cancel = True
                    continue
            inbox.put(line)
        inbox.put(None)

    threading.Thread(target=reader, daemon=True).start()
    while True:
        line = inbox.get()
        if line is None:
            return
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        op = request.get("op")
        if op == "quit":
            return
        if op == "cancel":
            runner._cancel = True
            continue
        runner._cancel = False
        handler = {"load": runner.load, "unload": runner.unload, "evict": runner.evict,
                   "run": runner.run, "status": runner.status, "defaults": runner.defaults}.get(op)
        if handler is None:
            runner.emit({"id": request.get("id"), "event": "error", "message": f"unknown op {op!r}"})
            continue
        handler(request)


if __name__ == "__main__":
    main()
