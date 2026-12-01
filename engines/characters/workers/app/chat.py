"""The chat tab of the media studio: a conversation answered by the local Qwen server, streamed to the browser.

Nothing here touches the GPU job queue: the request thread opens the upstream stream and forwards each delta as it
arrives, so the answer appears word by word (ThreadingHTTPServer gives every request its own thread). server.py only
routes: it opens the reply, hands over a function that writes one event, and closes the connection when this returns.
"""
import json
import urllib.error
import urllib.request

import media  # app/media.py: QWEN_URL and QWEN_MODEL, the same server the video tab rewrites prompts with

server = None  # server.py binds itself here (see attach): importing it back there would be circular

CHAT_SYS = "You are a helpful assistant in a media studio, where pictures and text become videos and 3D models."
CHAT_ROLES = ("user", "assistant")
MAX_CHAT_MESSAGES = 60
MAX_CHAT_CHARS = 60000  # every message's content plus the system prompt
QWEN_TIMEOUT = 300


def attach(app):
    """Bind the app's server module, so a bad request raises the app's own UserError (media.py does the same)."""
    global server
    server = app


def validate(body):
    """The (messages, system) of a chat request, or UserError: the model is only worth asking about a real conversation."""
    user_error = server.UserError
    messages = body.get("messages") if isinstance(body, dict) else None
    system = body.get("system", CHAT_SYS) if isinstance(body, dict) else CHAT_SYS
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_CHAT_MESSAGES:
        raise user_error(f"Send 1 to {MAX_CHAT_MESSAGES} messages.")
    total = len(system) if isinstance(system, str) else 0
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if role not in CHAT_ROLES or not isinstance(content, str):
            raise user_error('Each message is {"role": "user" or "assistant", "content": text}.')
        total += len(content)
    if not isinstance(system, str):
        raise user_error("The system prompt must be text.")
    if total > MAX_CHAT_CHARS:
        raise user_error(f"Keep the conversation under {MAX_CHAT_CHARS} characters.")
    return messages, system


def build_request(messages, system):
    """The streaming chat-completions request for the Qwen server: system prompt first, then the conversation as is."""
    body = {"model": media.QWEN_MODEL, "stream": True, "messages": [{"role": "system", "content": system}, *messages]}
    return urllib.request.Request(media.QWEN_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})


def deltas(response):
    """Each piece of answer text in the upstream Server-Sent Events stream, in order, stopping at [DONE].

    Only the answer text: a reasoning field (reasoning, reasoning_content, thinking) is the model's scratchpad, and
    showing it word by word would push the answer off screen.
    """
    for line in response:
        line = line.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue  # blanks, comments and any "event:" line
        payload = line[5:].strip()
        if payload == "[DONE]":
            return
        try:
            chunk = json.loads(payload)
        except ValueError:
            continue  # a half line is not worth ending the reply over
        for choice in chunk.get("choices") or ():
            text = choice.get("delta", {}).get("content") if isinstance(choice.get("delta"), dict) else None
            if text:
                yield text


def chat(body, send_event, open_reply):
    """Answer body with the studio's model, handing each event to send_event; open_reply() sends the reply headers.

    Validates before opening the reply, so a request this rejects can still be a plain 422. The upstream stream's own
    failures become one error event; the client hanging up ends the reply quietly.
    """
    messages, system = validate(body)
    open_reply()
    try:
        with urllib.request.urlopen(build_request(messages, system), timeout=QWEN_TIMEOUT) as response:
            for text in deltas(response):
                send_event({"delta": text})
    except (BrokenPipeError, ConnectionResetError):
        return
    except urllib.error.HTTPError as error:
        send_event({"error": f"The chat model answered {error.code} {error.reason}."})
        return
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as error:
        send_event({"error": f"The chat model did not answer ({getattr(error, 'reason', error)})."})  # "Connection refused", not "URLError(...)"
        return
    send_event({"done": True})
