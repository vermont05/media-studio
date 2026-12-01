"""The box's language model, called over plain HTTP with urllib (the same OpenAI-style server the
turnaround app uses): chat_stream() for streamed answers, complete_json() for a JSON answer.

config["llm"] = {url, model} comes from box.toml's [llm]; the server calls configure(config) once at
startup. Reasoning fields (reasoning / reasoning_content / thinking) are the model's scratchpad: they
are never forwarded, only the answer text.
"""
import json
import re
import urllib.error
import urllib.request

from .errors import UserError

DEFAULT_URL = "http://192.168.86.70:8900/v1/chat/completions"  # the turnaround app's QWEN_URL
DEFAULT_MODEL = "Qwen3.8 Flash Next"                            # ... and its QWEN_MODEL
TIMEOUT = 300.0
REASON_KEYS = ("reasoning", "reasoning_content", "thinking", "reasoning_details")
THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S)

_settings = None  # set by configure(): {"url":..., "model":...}
MODEL_ID = "chat-llm"   # the chat model's row in the residency table (modules/chat/module.json)
before_call = None      # set by the server where the studio manages the chat model's VRAM: loads it first


def configure(config):
    """Bind the box's [llm] table (called from server.prepare)."""
    global _settings
    _settings = dict((config or {}).get("llm") or {})


def endpoint():
    """The (url, model) to call, falling back to the turnaround defaults when box.toml says nothing."""
    settings = _settings or {}
    return str(settings.get("url") or DEFAULT_URL), str(settings.get("model") or DEFAULT_MODEL)


def request(messages, *, stream=False, temperature=0.7, max_tokens=1200):
    """The chat-completions request for these messages."""
    url, model = endpoint()
    body = {"model": model, "messages": messages, "stream": stream,
            "temperature": temperature, "max_tokens": max_tokens}
    return urllib.request.Request(url, data=json.dumps(body).encode(),
                                  headers={"Content-Type": "application/json"})


def _content_of(message):
    """An assistant message's answer text, reasoning fields dropped,  ... blocks stripped."""
    content = message.get("content") if isinstance(message, dict) else None
    text = content if isinstance(content, str) else ""
    for key in REASON_KEYS:  # some servers answer in a reasoning field instead of content
        if not text and isinstance(message.get(key), str):
            text = message[key]
    return THINK_BLOCK.sub("", text).strip()


def chat_stream(messages, system=None):
    if before_call:
        before_call()
    """Each piece of the answer, in order, as it arrives. messages is [{"role","content"}, ...]."""
    body = ([{"role": "system", "content": system}] if system else []) + list(messages)
    with urllib.request.urlopen(request(body, stream=True), timeout=TIMEOUT) as response:
        for line in response:
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue  # blanks, comments, "event:" lines
            payload = line[5:].strip()
            if payload == "[DONE]":
                return
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue  # a half line is not worth ending an answer over
            for choice in chunk.get("choices") or ():
                delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else None
                text = delta.get("content") if delta else None
                if text:
                    yield text


def complete_json(system, user):
    """One non-streamed call whose answer must be a JSON object: strict first, then the first {...} block."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if before_call:
        before_call()
    with urllib.request.urlopen(request(messages), timeout=TIMEOUT) as response:
        data = json.load(response)
    choices = data.get("choices") or []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
    text = _content_of(message)
    if not text:
        raise UserError("The language model answered nothing.")
    try:
        value = json.loads(text)
    except ValueError:
        block = _first_object(text)
        if not block:
            raise UserError(f"The language model did not answer with JSON: {text[:160]}")
        try:
            value = json.loads(block)
        except ValueError as error:
            raise UserError(f"The language model's JSON is broken ({error}): {block[:160]}")
    if not isinstance(value, dict):
        raise UserError("The language model's answer is not a JSON object.")
    return value


def _first_object(text):
    """The first balanced {...} block in text, or None (a model that wraps JSON in prose)."""
    start = text.find("{")
    while start >= 0:
        depth, inside = 0, False
        for index in range(start, len(text)):
            char = text[index]
            if char == "{":
                depth += 1
                inside = True
            elif char == "}":
                depth -= 1
                if inside and depth == 0:
                    return text[start:index + 1]
        start = text.find("{", start + 1)
    return None
