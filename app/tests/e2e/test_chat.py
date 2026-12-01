#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E chat module: send → the reply streams in → Stop cuts it → New chat clears → Save as text.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_chat.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

INPUT = "Ask something. Enter sends, Shift+Enter starts a new line."
FULL = "A synthetic studio reply, written for the click-through test harness."


def replies(page):
    return page.locator(".card:has(.chip:has-text('assistant'))")


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "chat")
    try:
        page = harness.page
        harness.nav("chat")

        def send():
            harness.type(INPUT, "Give me a line for the test page.")
            harness.primary("Send").click()
            page.wait_for_selector(".card:has(.chip:has-text('user'))", timeout=15000)
            page.wait_for_selector("button:has-text('Stop'):not([hidden])", timeout=15000)
        harness.step("send a message (the bubble appears, Stop shows)", send)

        def streamed():
            deadline = time.time() + 60
            seen = ""
            while time.time() < deadline:
                text = replies(page).last.inner_text()
                if len(text) > len(seen):
                    seen = text
                if FULL.split(" ")[-1] in text:
                    return
                page.wait_for_timeout(300)
            raise AssertionError(f"the reply stopped growing at: {seen[-120:]!r}")
        harness.step("the reply streams in word by word", streamed)

        harness.step("the finished reply is the full sentence",
                     lambda: assert_eq(replies(page).last.inner_text().strip().count(FULL), 1,
                                        "the streamed reply is not the sentence the model sent"))

        def stop():
            harness.type(INPUT, "And another line.")
            harness.primary("Send").click()
            page.wait_for_selector("button:has-text('Stop'):not([hidden])", timeout=15000)
            page.wait_for_timeout(900)                       # a couple of words have landed
            page.locator("button:has-text('Stop')").click()
            page.wait_for_selector("span:has-text('stopped')", timeout=15000)
            page.wait_for_selector("button:has-text('Stop')", state="hidden", timeout=15000)
            text = replies(page).last.inner_text()
            assert FULL.split(" ")[-1] not in text, f"Stop did not cut the stream:\n{text[:300]}"
            assert len(text.strip()) > 0, "Stop left the reply empty (the bubble should keep the words that arrived)"
        harness.step("Stop cuts the stream mid-reply (the words so far stay)", stop)

        def new_chat():
            page.locator("button:has-text('New chat')").click()
            page.wait_for_timeout(400)
            assert page.locator(".card:has(.chip:has-text('user'))").count() == 0, "New chat left the messages behind"
            assert replies(page).count() == 0, "New chat left the replies behind"
        harness.step("New chat clears the conversation", new_chat)

        def save_as_text():
            harness.type(INPUT, "One more line, please.")
            harness.primary("Send").click()
            deadline = time.time() + 60
            while time.time() < deadline and FULL.split(" ")[-1] not in replies(page).last.inner_text():
                page.wait_for_timeout(400)
            replies(page).last.locator("button:has-text('Save as text')").click()
            note = harness.toast_text()
            assert "Saved as asset" in note, f"Save as text answered: {note}"
            texts = box.api("/api/assets?kind=text&limit=10")["assets"]
            assert texts, "the chat reply did not become a text asset"
        harness.step("Save as text makes the reply a text asset", save_as_text)

        harness.step("the panel page prints no null/undefined", lambda: harness.scan_no_null("the Chat panel"))
        return harness.finish()
    finally:
        box.stop()


if __name__ == "__main__":
    sys.exit(main())
