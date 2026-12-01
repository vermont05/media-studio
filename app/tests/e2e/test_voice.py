#!/home/vermont/Wan2GP/.venv/bin/python -I
"""E2E Voice tab: add a voice from a wav (waveform + cut) → clone it with an @mention → Speak → save a
take as a new voice → design/random/dialogue modes → the model select's limits. No GPU: every model runs
the fake media runner.

Run with the Wan2GP venv's python:  /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/test_voice.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support
from support import assert_eq

TEXT_PLACEHOLDER = "The words to speak. @ for a voice ingredient…"
NAME_PLACEHOLDER = "name: a-z, 0-9 and - (used as @name)"
TRANSCRIPT_PLACEHOLDER = "exactly what the clip says (optional; blank = the model transcribes it)"
FILE_INPUT = "input[type='file']"
WAVE = "canvas.voice-wave"
CUT_FROM = "input[title='cut from (s)']"
CUT_TO = "input[title='cut to (s, 0 = end)']"


def voices(box):
    return {item["name"] for item in box.api("/api/voices")["voices"]}


def speak_job(box, text, seconds=120):
    """The job for one spoken line. The submit is async and the server dedupes an identical request
    (a re-fired click comes back `duplicate: true`), so match the job by the text the panel sent."""
    wanted = text.strip().replace("@", "")   # the server resolves @mentions, so the job's text has no '@'
    deadline = time.time() + 45
    job_id = None
    while time.time() < deadline:
        for row in box.api("/api/jobs?limit=10")["jobs"]:
            if row.get("module") == "voice" and (row.get("params") or {}).get("text") == wanted:
                job_id = row["id"]
                break
        if job_id:
            break
        time.sleep(0.3)
    if job_id is None:
        raise AssertionError(f"no voice job for {text!r} showed up\n{box.server_log()}")
    return box.wait_job(job_id, seconds)


def main():
    box = support.Box(turnaround=False).start()
    harness = support.Harness(box, "voice")
    try:
        page = harness.page
        harness.goto()

        def opened():
            harness.nav("voice")
            page.wait_for_selector(".voice-drop", timeout=15000)
            page.wait_for_selector("button:has-text('Record from mic')", timeout=15000)
            assert "Drop an audio or video clip" in page.locator(".voice-drop").inner_text()
            assert "No saved voices yet" in harness.body_text(), "a fresh box should have no voices"
        harness.step("open the Voice tab (add-a-voice drop, mic row, empty voices card)", opened)

        def picked():
            page.set_input_files(FILE_INPUT, {"name": "narrator take.wav", "mimeType": "audio/wav",
                                              "buffer": support.wav_bytes(2)})
            page.wait_for_selector(WAVE, timeout=15000)
            page.wait_for_selector("audio[src^='/files/']", timeout=15000)
            page.wait_for_selector(f"{CUT_FROM}:visible", timeout=15000)
            drawn = page.evaluate("""() => {
                const canvas = document.querySelector('canvas.voice-wave');
                const data = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
                const seen = new Set();
                for (let i = 0; i < data.length; i += 4) seen.add(`${data[i]},${data[i + 1]},${data[i + 2]}`);
                return seen.size;
            }""")
            assert drawn >= 3, f"the waveform canvas shows {drawn} colour(s): nothing was drawn"
        harness.step("pick a wav: the add form opens with a canvas waveform drawn from the audio", picked)

        def saved():
            harness.field(NAME_PLACEHOLDER).fill("fox voice")
            page.locator(CUT_FROM).fill("0.2")
            page.locator(CUT_TO).fill("1.6")
            harness.field(TRANSCRIPT_PLACEHOLDER).fill("the words the reference says")
            page.locator("button:has-text('Save voice')").last.click()
            page.wait_for_selector(".voice-item", timeout=20000)
            assert "@fox-voice" in page.locator(".voice-item").first.inner_text()
            assert "fox-voice" in voices(box), sorted(voices(box))
            listed = [item for item in box.api("/api/voices")["voices"] if item["name"] == "fox-voice"][0]
            assert 1.0 <= listed["duration"] <= 2.0, f"the cut measured {listed['duration']}s"
            assert listed["ref_text"] == "the words the reference says"
            types = {(i["name"], i.get("type")) for i in box.api("/api/ingredients")["ingredients"]}
            assert ("fox-voice", "voice") in types, sorted(types)
        harness.step("cut 0.2-1.6 s, name it, transcript: the list shows @fox-voice (a voice ingredient)", saved)

        def playable():
            audio = page.locator(".voice-item audio").first
            assert "/files/" in (audio.get_attribute("src") or ""), audio.get_attribute("src")
            page.locator(".voice-item").first.click()
            hint = page.locator(".voice-modehint").inner_text()
            assert "Clone" in page.locator(".voice-tabs button[aria-pressed='true']").first.inner_text()
            assert "fox-voice" in hint, hint
        harness.step("the voice row has a player; clicking it selects the voice (Clone mode)", playable)

        def speak_clone():
            harness.type(TEXT_PLACEHOLDER, "Hello there, @fox")
            page.wait_for_selector(".mention-picker:not([hidden]) .mention-item", timeout=15000)
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            value = harness.field(TEXT_PLACEHOLDER).input_value()
            assert "@fox-voice" in value, f"Enter left the field as {value!r}"
            harness.submit("Speak").click()
            page.wait_for_selector(".jstep", timeout=30000)
            job = speak_job(box, value)
            assert_eq(job["status"], "done", f"the clone job ended {job['status']}: {job['error']}")
            assert_eq(job["params"].get("inputs"), [listed_id(box)], "the job ran on the wrong reference")
            names = [step["name"] for step in job["steps"]]
            assert "Load model" in names and "Speak take 1" in names and "Post-process" in names, names
        harness.step("clone the voice with an @mention and Speak (the step list walks Load → Speak → Post-process)",
                     speak_clone)

        def in_history():
            page.wait_for_selector(".voice-history .card:has(audio) button:has-text('save as voice')", timeout=30000)
            card = page.locator(".voice-history .card:has(audio)").first
            assert "Hello there" in card.inner_text(), card.inner_text()[:200]
            assert "clone" in card.inner_text(), "the history line is not marked as a clone"
            assert "download" in card.inner_text()
        harness.step("the spoken line lands in History with a player and a download link", in_history)

        def saved_take():
            page.locator("button:has-text('save as voice')").last.click()
            page.wait_for_selector(".modal input[type='text']", timeout=15000)
            page.locator(".modal input[type='text']").fill("taken-voice")
            page.locator(".modal button:has-text('Save as voice')").click()
            page.wait_for_selector(".modal-back", state="detached", timeout=15000)
            assert "taken-voice" in voices(box), sorted(voices(box))
            page.wait_for_selector(".voice-item:has-text('@taken-voice')", timeout=15000)
        harness.step("save as voice: the take becomes @taken-voice in the voice list", saved_take)

        def design():
            harness.tab("Design a voice").click()
            page.locator("button[title='female']").click()
            page.locator("button[title='low pitch']").click()
            assert page.locator("button[title='female']").get_attribute("aria-pressed") == "true"
            page.locator("button[title='high pitch']").click()
            assert page.locator("button[title='low pitch']").get_attribute("aria-pressed") == "false", \
                "one pitch at a time: the second pitch must replace the first"
            harness.type(TEXT_PLACEHOLDER, "A designed voice reads this line.")
            harness.submit("Speak").click()
            job = speak_job(box, "A designed voice reads this line.")
            assert_eq(job["status"], "done", f"the design job ended {job['status']}: {job['error']}")
            assert_eq(job["params"].get("instruct"), ["female", "high pitch"], job["params"].get("instruct"))
            assert_eq(job["params"].get("mode"), "design")
        harness.step("design mode: attribute chips (one per group) build the voice", design)

        def dialogue():
            harness.tab("Dialogue").click()
            page.wait_for_selector("select[title='Speaker 1 voice']", timeout=15000)
            text = harness.field(TEXT_PLACEHOLDER).input_value()
            assert "Speaker 1:" in text and "Speaker 2:" in text, f"the speaker lines were not filled in: {text!r}"
            harness.type(TEXT_PLACEHOLDER, "Speaker 1: Are you ready?\nSpeaker 2: I have been ready for years.")
            page.select_option("select[title='Speaker 1 voice']", index=1)
            page.select_option("select[title='Speaker 2 voice']", index=2)   # a voice speaks with one voice only
            harness.submit("Speak").click()
            job = speak_job(box, "Speaker 1: Are you ready?\nSpeaker 2: I have been ready for years.")
            assert_eq(job["status"], "done", f"the dialogue job ended {job['status']}: {job['error']}")
            assert len(job["params"].get("inputs") or []) == 2, job["params"].get("inputs")
            assert_eq(job["params"].get("mode"), "dialogue")
        harness.step("dialogue mode: Speaker lines + one saved voice per speaker", dialogue)

        def model_limits():
            harness.pick_option("Chatterbox multilingual")
            tabs = page.locator(".voice-tabs button[aria-pressed]").all_inner_texts()
            assert tabs == ["Clone a voice"], f"Chatterbox offers these modes: {tabs}"
            harness.pick_option("Qwen3-TTS")
            tabs = sorted(page.locator(".voice-tabs button[aria-pressed]").all_inner_texts())
            assert tabs == sorted(["Design a voice", "Preset speaker", "Clone a reference"]), f"Qwen3 modes: {tabs}"
            harness.pick_option("OmniVoice (default)")
            tabs = sorted(page.locator(".voice-tabs button[aria-pressed]").all_inner_texts())
            assert tabs == sorted(["Clone a voice", "Design a voice", "Random voice", "Dialogue"]), f"OmniVoice modes: {tabs}"
        harness.step("the model select only offers the modes each model has", model_limits)

        def language_and_advanced():
            lang = page.locator("input[list='voice-langs']")
            lang.fill("Japanese")
            options = page.locator("#voice-langs option").count()
            assert options >= 600, f"the language list has {options} entries"
            page.locator("details.card summary").click()
            page.wait_for_selector("details.card[open] input[type='range']", timeout=15000)
            steps = page.locator("details.card input[type='range']").first
            steps.fill("16")
            steps.evaluate("el => el.dispatchEvent(new Event('input', {bubbles: true}))")
            assert "twice as fast" in harness.body_text()
        harness.step("the 646-language search field and the advanced sliders (16 steps = 2x faster)",
                     language_and_advanced)

        def takes():
            page.locator("input[type='number'][max='4']").fill("2")
            harness.tab("Random voice").click()
            harness.type(TEXT_PLACEHOLDER, "Two random takes of one line.")
            harness.submit("Speak").click()
            job = speak_job(box, "Two random takes of one line.")
            assert_eq(job["status"], "done", f"the takes job ended {job['status']}: {job['error']}")
            assert_eq(len(job["outputs"]), 2, f"takes 2 produced {len(job['outputs'])} outputs")
            names = [step["name"] for step in job["steps"]]
            assert "Speak take 2" in names, names
        harness.step("takes: one job speaks the line twice (Speak take 1 + Speak take 2)", takes)

        def mic_row():
            mic = page.locator("button:has-text('Record from mic')")
            assert mic.count() == 1 and mic.is_visible(), "the mic row must be present in a browser with MediaRecorder"
        harness.step("the mic row is offered (MediaRecorder browsers only)", mic_row)

        harness.step("the panel page prints no null/undefined", lambda: harness.scan_no_null("the Voice panel"))
        return harness.finish()
    finally:
        box.stop()


def listed_id(box):
    return [item["id"] for item in box.api("/api/voices")["voices"] if item["name"] == "fox-voice"][0]


if __name__ == "__main__":
    sys.exit(main())
