"""The chat module: no GPU, no runtime, no jobs.

The panel talks to POST /api/chat (studio/server.py → studio/llm.chat_stream), which streams the answer
on the request's own thread. There is deliberately nothing to queue here: create() and run() only say so,
so a job sent to this module fails with a clear message instead of sitting in the queue.
"""
from studio.errors import UserError

CHAT_NOTE = "Chat answers in its own panel (POST /api/chat); it never runs as a job."


def create(action, body, ctx):
    """No job path exists for chat — say that plainly rather than queueing an empty job."""
    raise UserError(CHAT_NOTE)


def run(job, ctx):
    """Same as create(): the chat is answered by the server route, not by the worker thread."""
    raise UserError(CHAT_NOTE)
