#!/usr/bin/env python3 -I
"""Fake runner: the runner protocol (runtimes/protocol.md) simulated with sleeps, no GPU.

Used by the tests and by the demo module's 'fake' runtime. One model lives here:
disk -> (load) -> vram; unload keeps it in RAM; evict drops it to disk. A run writes one small text
file, or settings["batch_size"] of them (an image batch, like the real runtimes). `defaults` answers
{} — the fake has no factory settings. Run --slow multiplies every delay 4x so progress is easy to watch.
"""
import json
import sys
import time

SLOW = 4.0
DISK_LOAD = 3.0
RAM_LOAD = 0.5
UNLOAD = 0.2
RUN = 2.0
RUN_STEPS = 4


class Runner:
    """The simulated box: one model, its place (disk|ram|vram), and a cancel flag checked during sleeps."""

    def __init__(self, slow):
        self.slow = slow
        self.model = None
        self.state = "disk"
        self._cancel = False

    def emit(self, event):
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()

    def sleep(self, seconds, rid=None, stage=""):
        """Interruptible sleep in 50 ms slices so cancel can cut it short."""
        left = seconds * self.slow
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
        start = 0.6 if from_ram else 0.1
        self.emit({"id": rid, "event": "progress", "stage": "read files", "fraction": start})
        if not self.sleep(DISK_LOAD if not from_ram else RAM_LOAD):
            self.emit({"id": rid, "event": "error", "message": "cancelled"})
            return
        self.state = "vram"
        self.model = model
        self.emit({"id": rid, "event": "done", "vram_mib": 4096, "ram_mib": 8192})

    def unload(self, request):
        rid = request.get("id")
        if not self.sleep(UNLOAD):
            self.emit({"id": rid, "event": "error", "message": "cancelled"})
            return
        if self.state == "vram":
            self.state = "ram"  # kept in RAM, like every real runtime does
        self.emit({"id": rid, "event": "done", "vram_mib": 0, "ram_mib": 8192})

    def evict(self, request):
        rid = request.get("id")
        self.model = None
        self.state = "disk"
        self.emit({"id": rid, "event": "done", "vram_mib": 0, "ram_mib": 0})

    def defaults(self, request):
        """The runtime's factory settings for a model: the fake has none, and {} is the honest answer."""
        self.emit({"id": request.get("id"), "event": "done", "settings": {}})

    def run(self, request):
        """Simulates a run; settings["batch_size"] is how many files come out (image batches, like the real ones)."""
        rid, model, settings = request.get("id"), request.get("model"), request.get("settings") or {}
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
            path = f"{out_dir}/fake-{stamp}-{rid}-{index}.txt"
            with open(path, "w") as target:
                target.write(f"model={model} prompt={settings.get('prompt', '')}\n")
            paths.append(path)
        self.emit({"id": rid, "event": "done", "files": paths})

    def status(self, request):
        self.emit({"id": request.get("id"), "event": "done",
                   "model": self.model if self.state != "disk" else None, "state": self.state})


def main():
    """Read JSON lines until quit or stdin closes; non-JSON lines on input are ignored.
    The reading runs in its own thread so a cancel op can interrupt a run in progress —
    a serial read would only see the cancel after the current op finished."""
    import queue
    import threading
    runner = Runner(SLOW if "--slow" in sys.argv[1:] else 1.0)
    inbox = queue.Queue()

    def reader():
        for line in sys.stdin:
            text = line.strip()
            if text.startswith("{"):   # a cancel is handled right here: the main loop may be sleeping in a run
                try:
                    incoming = json.loads(text)
                except ValueError:
                    incoming = None
                if incoming and incoming.get("op") == "cancel":
                    runner._cancel = True
                    continue
            inbox.put(line)
        inbox.put(None)   # stdin closed: the loop below stops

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
        sys.stdout.write(json.dumps({"log": f"{op} done"}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
