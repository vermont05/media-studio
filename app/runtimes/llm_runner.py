"""The chat model as a runtime the residency manager can load and unload, like the studio's own models.

The model itself runs in its own server (lianli: Inkling 2 Mini in Basalt, behind the :8900 proxy). This runner
holds nothing; it speaks the runner protocol (app/tests/protocol.md) on stdin/stdout and turns
    load   -> POST <base>/v1/load    (Basalt loads the model into VRAM now, not on the first chat request)
    unload -> POST <base>/v1/unload  (VRAM freed for a studio job; a chat answering right now is waited for)
    evict  -> the same as unload
    status -> GET  <base>/v1/models
so one GPU owner rule covers chat and the studio: opening Chat (or an agent's POST /api/intent {"module":
"chat"}) unloads the studio model and loads the chat model; any studio job unloads the chat model first.

Settings come from the environment the server gives it (studio/config.py, from studio.toml [llm]):
LLM_BASE (http://host:port, without /v1/...) and LLM_MODEL (the model id the server lists). Stdlib only.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("LLM_BASE", "http://127.0.0.1:8900").rstrip("/")
MODEL = os.environ.get("LLM_MODEL", "")
LOAD_TIMEOUT = 600        # a cold load from the SSD
BUSY_WAIT = 300           # an unload waits this long for a chat that is answering right now
DONE_STATES = ("loaded",)


def emit(**event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def call(method, path, body=None, timeout=30):
    """(status, json) from the model server; status 0 when it can't be reached."""
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}
    except (OSError, ValueError) as error:
        return 0, {"error": str(error)}


def model_body():
    return {"model": MODEL} if MODEL else {}


def vram_used(answer):
    gpu = ((answer or {}).get("machine") or {}).get("gpu") or {}
    try:
        return int(float(gpu.get("used_mib") or 0))
    except (TypeError, ValueError):
        return 0


def status():
    """("vram"|"disk", model id) from the server's model list."""
    code, answer = call("GET", "/v1/models", timeout=10)
    for entry in (answer or {}).get("data") or []:
        if not MODEL or entry.get("id") == MODEL:
            value = (entry.get("status") or {}).get("value")
            return ("vram" if value == "loaded" else "disk"), entry.get("id")
    return "disk", MODEL or None


def load(rid):
    emit(id=rid, event="progress", stage=f"loading {MODEL or 'the chat model'}", fraction=0.1)
    code, answer = call("POST", "/v1/load", model_body(), timeout=LOAD_TIMEOUT)
    if code == 200 and answer.get("status") in DONE_STATES:
        emit(id=rid, event="done", vram_mib=vram_used(answer), ram_mib=0)
    elif code == 0:
        emit(id=rid, event="error", message=f"the chat model server at {BASE} isn't answering ({answer.get('error')})")
    else:
        message = ((answer.get("error") or {}).get("message") if isinstance(answer.get("error"), dict)
                   else answer.get("error")) or f"HTTP {code}"
        emit(id=rid, event="error", message=f"the chat model server didn't load the model: {message}")


def unload(rid):
    deadline = time.time() + BUSY_WAIT
    while True:
        code, answer = call("POST", "/v1/unload", model_body(), timeout=60)
        if code == 200 or code == 404:        # unloaded, or nothing of ours to unload
            emit(id=rid, event="done")
            return
        if code == 0:                         # the server is gone: its VRAM is gone with it
            emit(id=rid, event="done")
            return
        if code == 409 and time.time() < deadline:   # a chat is answering: let it finish
            emit(id=rid, event="progress", stage="waiting for the chat answer to finish", fraction=0.5)
            time.sleep(2)
            continue
        emit(id=rid, event="error", message=f"the chat model server didn't unload (HTTP {code})")
        return


def main():
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        rid, op = request.get("id"), request.get("op")
        if op == "load":
            load(rid)
        elif op in ("unload", "evict"):
            unload(rid)
        elif op == "status":
            state, model = status()
            emit(id=rid, event="done", model=model, state=state)
        elif op == "defaults":
            emit(id=rid, event="done", settings={})
        elif op == "run":
            emit(id=rid, event="error", message="the chat model answers through POST /api/chat, not as a job")
        elif op == "cancel":
            pass                               # a load can't be interrupted from here; it finishes or fails
        elif op == "quit":
            return
        else:
            emit(id=rid, event="error", message=f"unknown op {op}")


if __name__ == "__main__":
    main()
