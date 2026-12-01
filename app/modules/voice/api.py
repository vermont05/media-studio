"""The Voice module: OmniVoice (WanGP's `omnivoice`, the model EM680's Voice Studio runs) speaks saved
voices, designed voices, random voices and two- or three-speaker dialogue. Qwen3-TTS and Chatterbox stay
as extra models, each with the modes it really has.

The settings keys are WanGP's own (models/TTS/omnivoice_handler.py): prompt = the words to speak;
alt_prompt = the voice instruction (design) OR the reference clip's transcript (clone);
audio_prompt_type "" design / "A" clone / "AB" two speakers / "ABD" three; audio_guide, audio_guide2,
audio_guide3 = the reference wavs; model_mode = the language ("auto" detects); duration_seconds 0 = auto;
num_inference_steps (32, 16 ≈ twice as fast); guidance_scale 2.0; seed.

OmniVoice has no speed key and no denoise key, so speed goes through ffmpeg's atempo and the cleanup
through afftdn after the take is done. Chatterbox has a pace key, so speed maps to that one.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

from studio.errors import UserError
from studio.voices import clip_duration

HERE = Path(__file__).resolve().parent
OPTIONS = json.loads((HERE / "voice-options.json").read_text())
LANGUAGES = OPTIONS["languages"]                     # OmniVoice's 646 languages (display names)
ATTRIBUTES = OPTIONS["instruct"]                      # gender / age / pitch / style / accent chips
SOUND_TAGS = OPTIONS["tags"]                          # [laughter], [sigh], … inserted in the text

OMNIVOICE = "omnivoice"
QWEN_MODELS = {"design": "qwen3_tts_voicedesign", "preset": "qwen3_tts_customvoice", "clone": "qwen3_tts_base"}
QWEN_SPEAKERS = ["serena", "vivian", "uncle_fu", "ryan", "aiden", "ono_anna", "sohee", "eric", "dylan"]
QWEN_LANGUAGES = ["auto", "english", "chinese", "japanese", "korean", "german", "french", "russian",
                  "portuguese", "spanish", "italian"]
CHATTERBOX = "chatterbox"
CHATTER_LANGS = {"ar": "Arabic", "da": "Danish", "de": "German", "el": "Greek", "en": "English",
                 "es": "Spanish", "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi",
                 "it": "Italian", "ja": "Japanese", "ko": "Korean", "ms": "Malay", "nl": "Dutch",
                 "no": "Norwegian", "pl": "Polish", "pt": "Portuguese", "ru": "Russian", "sv": "Swedish",
                 "sw": "Swahili", "tr": "Turkish", "zh": "Chinese"}
TRANSCRIBER = "nemotron_transcribe"
MODEL_CHOICES = ("omnivoice", "qwen3", "chatterbox")
MODES = {"omnivoice": ("clone", "design", "random", "dialogue"),
         "qwen3": ("design", "preset", "clone"),
         "chatterbox": ("clone",)}
SPEAKER_LINE = re.compile(r"^\s*Speaker\s*(\d+)\s*:", flags=re.IGNORECASE | re.MULTILINE)
MAX_TEXT = 6000
MAX_TAKES = 4
DEFAULT_STEPS = 32
DEFAULT_GUIDANCE = 2.0


def _number(value, low, high, label, default=None):
    """One bounded number from the form; the panel's sliders can only send this range, so a bad value
    is the user's edit of a raw request, not a stray empty field."""
    if value in (None, ""):
        if default is None:
            raise UserError(f"{label} needs a value.")
        value = default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise UserError(f"{label} must be a number.")
    if not low <= number <= high:
        raise UserError(f"{label} is between {low:g} and {high:g}.")
    return number


def _slug(name):
    """The ingredient name a typed voice name becomes: lowercase, digits and '-' (the name rules are
    studio/ingredients.py's, and the panel shows the hint, so here we only make the file stem usable)."""
    base = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40]
    return base or "voice"


def _valid_instruct(tags):
    """Each attribute chip must be one of the model's own tags, and no group twice (OmniVoice treats
    each group as mutually exclusive)."""
    seen = set()
    checked = []
    for tag in tags:
        text = str(tag).strip().lower()
        group = next((g for g, values in ATTRIBUTES.items() if text in values), None)
        if group is None:
            raise UserError(f"'{tag}' isn't a voice attribute the model knows.")
        if group in seen:
            raise UserError(f"Pick one {group} at a time ({', '.join(ATTRIBUTES[group])}).")
        seen.add(group)
        checked.append(text)
    return checked


def _speaker_lines(text, count):
    """The dialogue's speaker lines: every line 'Speaker N:', 1..count, all of them present."""
    found = {int(match.group(1)) for match in SPEAKER_LINE.finditer(text)}
    missing = [n for n in range(1, count + 1) if n not in found]
    extra = [n for n in sorted(found) if n > count]
    if missing:
        raise UserError("Dialogue mode needs a line per speaker: "
                        + ", ".join(f"Speaker {n}:" for n in missing))
    if extra:
        raise UserError(f"The text names Speaker {', Speaker '.join(str(n) for n in extra)}, "
                        f"but only {count} voices are picked.")


def _form(body):
    """The panel's form, validated: model + mode + the voice fields that mode needs + the shape knobs."""
    texts = body.get("texts")
    if texts is not None:
        if not isinstance(texts, list) or not texts or len(texts) > 100 or any(not isinstance(t, str) for t in texts):
            raise UserError("texts must be a list of 1 to 100 lines.")
        texts = [t.strip() for t in texts]
    else:
        texts = [str(body.get("text") or "").strip()]
    if any(not text for text in texts):
        raise UserError("Type the words to speak first.")
    if any(len(text) > MAX_TEXT for text in texts):
        raise UserError(f"Keep each line under {MAX_TEXT} characters.")
    text = texts[0]
    model = str(body.get("model") or "omnivoice").strip().lower()
    if model not in MODEL_CHOICES:
        raise UserError(f"Model is one of: {', '.join(MODEL_CHOICES)}.")
    mode = str(body.get("mode") or "clone").strip().lower()
    if mode not in MODES[model]:
        raise UserError(f"{model} speaks in these modes: {', '.join(MODES[model])}.")
    tags = _valid_instruct([item for item in (body.get("instruct") or []) if str(item).strip()]) \
        if mode in ("design", "clone") else []
    if mode == "clone":
        tags = [tag for tag in tags if not tag.endswith(" accent")]   # a clone keeps the clip's accent
    voice = str(body.get("description") or body.get("voice") or "").strip() if mode == "design" else str(body.get("voice") or "").strip()
    if model == "qwen3" and mode == "design" and not voice:
        raise UserError("Design mode needs a voice description, for example 'a low warm male voice, unhurried'.")
    if model == "qwen3" and mode == "preset" and voice not in QWEN_SPEAKERS:
        raise UserError(f"Preset mode needs one of: {', '.join(QWEN_SPEAKERS)}.")
    language = str(body.get("language") or "auto").strip()
    if model == "omnivoice":
        if language.lower() != "auto" and language not in LANGUAGES:
            raise UserError("Language is Auto-detect or one of the model's 646 languages.")
        language = "auto" if language.lower() == "auto" else language
    elif model == "qwen3":
        language = (language or "auto").lower()
        if language not in QWEN_LANGUAGES:
            raise UserError(f"Language is one of: {', '.join(QWEN_LANGUAGES)}.")
    else:
        language = (language or "en").lower()
        if language not in CHATTER_LANGS:
            raise UserError(f"Chatterbox speaks: {', '.join(sorted(CHATTER_LANGS))}.")
    seed = int(_number(body.get("seed"), -1, 2 ** 31 - 1, "The seed", -1))
    duration = int(_number(body.get("duration_seconds"), 0, 600, "Max duration", 0))
    steps = int(_number(body.get("steps"), 8, 64, "Quality steps", DEFAULT_STEPS))
    guidance = _number(body.get("guidance"), 1.0, 4.0, "Guidance", DEFAULT_GUIDANCE)
    speed = _number(body.get("speed"), 0.5, 2.0, "Speed", 1.0)
    takes = int(_number(body.get("takes"), 1, MAX_TAKES, "Takes", 1))
    ids = [str(item) for item in (body.get("voice_ids") or []) if str(item).strip()]
    if mode == "clone" and voice and not ids:
        ids = [voice]
    ids = list(dict.fromkeys(ids))
    if mode == "clone" and len(ids) > 1:
        raise UserError("Clone mode takes one voice.")
    if mode == "dialogue":
        if not 2 <= len(ids) <= 3:
            raise UserError("Dialogue mode needs 2 or 3 saved voices.")
        _speaker_lines(text, len(ids))
    return {
        "action": "speak", "model": model, "mode": mode, "text": text, "texts": texts, "language": language,
        "instruct": tags, "voice": voice, "voice_ids": ids,
        "reference_text": str(body.get("reference_text") or "").strip(),
        "seed": seed, "duration_seconds": duration, "steps": steps, "guidance": guidance,
        "speed": speed, "denoise": bool(body.get("denoise", True)), "takes": takes,
    }


def create(action, body, ctx):
    """speak takes the form; clone_from is clone mode with the picked clip as the reference;
    transcribe runs the Nemotron transcriber over one clip (the add-voice form's transcript helper)."""
    if action not in ("speak", "clone_from", "transcribe"):
        raise UserError(f"voice has no action {action}.")
    if action == "transcribe":
        inputs = [str(item) for item in (body.get("inputs") or [])]
        if len(inputs) != 1:
            raise UserError("Transcribe takes exactly one audio clip.")
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or asset["kind"] not in ("audio", "video"):
            raise UserError("Transcribe needs an audio or video clip.")
        return {"action": "transcribe", "inputs": inputs}
    if action == "clone_from":
        body = dict(body)
        body["mode"] = "clone"
        body["model"] = str(body.get("model") or "omnivoice")
    form = _form(body)
    if form["mode"] in ("clone", "dialogue"):
        # The reference is a saved voice, a picked clip, or the @-mentioned voice in the text: the
        # mentions arrive as inputs, so an @voice in clone mode is the reference (EM680's shortcut).
        mentioned = [str(item) for item in (body.get("ingredients") or [])]
        picked = [str(item) for item in (body.get("inputs") or [])]
        if form["mode"] == "clone":
            wanted = form["voice_ids"] or mentioned[:1] or picked[:1]
        else:
            wanted = form["voice_ids"] or picked
        refs = list(dict.fromkeys([item for item in (wanted + mentioned + picked) if item]))
        if form["mode"] == "clone" and not refs:
            raise UserError("Clone mode needs a voice: pick one on the left, @-mention it, or pick an audio clip.")
        if form["mode"] == "dialogue" and len(refs) < 2:
            raise UserError("Dialogue mode needs 2 or 3 voices.")
        for asset_id in refs[:3]:
            asset = ctx.db.get_asset(asset_id)
            if asset is None or asset["kind"] != "audio":
                raise UserError(f"'{asset_id}' isn't an audio asset, so it can't be a voice reference.")
        form["voice_ids"] = refs[:3] if form["mode"] == "dialogue" else refs[:1]
        form["inputs"] = form["voice_ids"]
    return form


# ---------- the settings, one function per model (the tests print these) ----------

def omnivoice_settings(base, form, refs):
    """OmniVoice's settings for one take. refs = [{path, ref_text}] in speaker order (1 for clone,
    2-3 for dialogue); alt_prompt is the reference transcript for a clone and the attribute list for
    a design; a design with no attributes is the model's auto voice, and random always is."""
    settings = dict(base)
    mode = form["mode"]
    settings.update({
        "model_type": OMNIVOICE,
        "prompt": form["text"],
        "model_mode": form["language"] or "auto",
        "duration_seconds": int(form["duration_seconds"]),
        "num_inference_steps": int(form["steps"]),
        "guidance_scale": float(form["guidance"]),
        "temperature": 0.1,
        "pause_seconds": 0.2,
        "seed": int(form["seed"]),
        "repeat_generation": 1,
        "negative_prompt": "",
    })
    if mode == "clone":
        settings["audio_prompt_type"] = "A"
        settings["audio_guide"] = str(refs[0]["path"])
        # With attributes picked, OmniVoice reads alt_prompt as a voice instruction; without them it is
        # the reference clip's transcript (blank lets the runner transcribe it).
        settings["alt_prompt"] = ", ".join(form["instruct"]) if form["instruct"] \
            else (form["reference_text"] or str(refs[0].get("ref_text") or ""))
    elif mode == "dialogue":
        settings["audio_prompt_type"] = "AB" if len(refs) == 2 else "ABD"
        settings["audio_guide"] = str(refs[0]["path"])
        settings["audio_guide2"] = str(refs[1]["path"])
        if len(refs) == 3:
            settings["audio_guide3"] = str(refs[2]["path"])
        lines = [f"Speaker {index}: {str(item.get('ref_text') or '').strip()}"
                 for index, item in enumerate(refs, 1) if str(item.get("ref_text") or "").strip()]
        settings["alt_prompt"] = "\n".join(lines)
    elif mode == "design":
        settings["audio_prompt_type"] = ""
        settings["alt_prompt"] = ", ".join(form["instruct"])
    else:  # random: a blank instruction is the model's auto voice, re-rolled every take
        settings["audio_prompt_type"] = ""
        settings["alt_prompt"] = ""
    if mode != "dialogue":
        settings.pop("audio_guide2", None)
        settings.pop("audio_guide3", None)
    return settings


def qwen3_settings(base, form, refs=()):
    """The existing Qwen3-TTS path, unchanged in shape: design writes the voice, preset names a
    speaker, clone copies one reference (audio_prompt_type "A", alt_prompt = its transcript)."""
    model = QWEN_MODELS[form["mode"]]
    settings = dict(base)
    settings.update({
        "model_type": model,
        "prompt": form["text"],
        "model_mode": form["voice"] if form["mode"] == "preset" else form["language"],
        "duration_seconds": int(form["duration_seconds"]) or 60,
        "seed": int(form["seed"]),
        "repeat_generation": 1,
    })
    if form["mode"] == "design":
        settings["alt_prompt"] = form["voice"]
        settings["audio_prompt_type"] = ""
    elif form["mode"] == "preset":
        settings["alt_prompt"] = ""
        settings["audio_prompt_type"] = ""
    else:
        settings["audio_guide"] = str(refs[0]["path"])
        settings["audio_prompt_type"] = "A"
        settings["alt_prompt"] = form["reference_text"] or str(refs[0].get("ref_text") or "")
    return settings


def chatterbox_settings(base, form, ref_path):
    """Chatterbox clones a reference and speaks a language by code; its pace key is the speed knob
    (0.5 = normal, 1.0 = double), so no ffmpeg atempo pass is needed here."""
    settings = dict(base)
    custom = dict(settings.get("custom_settings") or {})
    custom.setdefault("exaggeration", 0.5)
    custom["pace"] = round(min(1.0, max(0.2, 0.5 * float(form["speed"]))), 2)
    settings.update({
        "model_type": CHATTERBOX,
        "prompt": form["text"],
        "model_mode": form["language"],
        "audio_prompt_type": "A",
        "audio_guide": str(ref_path),
        "repeat_generation": 1,
        "temperature": 0.8,
        "custom_settings": custom,
    })
    return settings


def transcribe_settings(base, clip_path, context=""):
    """The Nemotron transcriber over one clip: task 0 (transcribe), one speaker, plain text output."""
    settings = dict(base)
    custom = dict(settings.get("custom_settings") or {})
    custom.update({"speakers": 1, "speaker_names": "", "word_timestamps": 0,
                   "style": "verbatim", "target_language": "English", "output": "audio"})
    settings.update({
        "model_type": TRANSCRIBER,
        "prompt": context or "",
        "audio_guide": str(clip_path),
        "audio_prompt_type": "A",
        "model_mode": 0,
        "num_inference_steps": 1,
        "guidance_scale": 1.0,
        "duration_seconds": 0,
        "repeat_generation": 1,
        "custom_settings": custom,
    })
    return settings


# ---------- the ffmpeg post-process (the model has no speed / denoise keys) ----------

def postprocess(paths, speed=1.0, denoise=False):
    """Speed and cleanup on the finished wavs: ffmpeg's atempo (0.5-2.0, exactly our slider) and
    afftdn. A missing ffmpeg leaves the takes as spoken, with the form's speed noted in the log."""
    if speed == 1.0 and not denoise:
        return list(paths)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return list(paths)
    filters = []
    if speed != 1.0:
        filters.append(f"atempo={round(float(speed), 3)}")
    if denoise:
        filters.append("afftdn")
    done = []
    for path in paths:
        source = Path(path)
        if not source.is_file() or source.suffix.lower() not in (".wav", ".mp3", ".flac", ".ogg"):
            done.append(path)
            continue
        target = source.with_name(f"{source.stem}-voiced{source.suffix.lower()}")
        answer = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(source), "-af", ",".join(filters),
                                 str(target)], capture_output=True, text=True, timeout=600)
        if answer.returncode or not target.is_file():
            done.append(path)   # keep the take as spoken rather than lose it over a filter
            continue
        target.replace(source)
        done.append(path)
    return done


def as_wav(path):
    """Keep spoken outputs in a format callers can depend on."""
    source = Path(str(path))
    if source.suffix.lower() == ".wav":
        return source
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise UserError("ffmpeg is needed to convert this voice output to WAV.")
    target = source.with_suffix(".wav")
    answer = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(source), "-c:a", "pcm_s16le",
                             str(target)], capture_output=True, text=True, timeout=300)
    if answer.returncode or not target.is_file():
        raise UserError("The voice output could not be converted to WAV.")
    return target


def _step(ctx, name, detail=None, fraction=None):
    """ctx.step is None outside the job queue (the settings snapshots call run() directly)."""
    if ctx.step is not None:
        ctx.step(name, detail, fraction)


def _report(ctx, take=None):
    """Route the runner's progress: the residency's load lines belong to "Load model" (jobs.py maps
    "loading:"/"warm" there); everything else to the take's own step."""
    def report(stage, fraction):
        stage = str(stage)
        if stage == "warm" or stage.startswith("loading:"):
            ctx.progress(stage, fraction)
        elif take is not None and ctx.step is not None:
            ctx.step(f"Speak take {take}", stage, fraction)
        elif ctx.step is not None:
            ctx.step("Speak", stage, fraction)
        else:
            ctx.progress(stage, fraction)
    return report


def _run_transcribe(job, ctx, params):
    """The transcript helper: run Nemotron over the clip, answer with a text asset the panel reads."""
    inputs = list(params.get("inputs") or [])
    asset = ctx.db.get_asset(inputs[0]) if inputs else None
    if asset is None or not Path(str(asset["path"])).is_file():
        raise UserError("The clip to transcribe is no longer in the library.")
    if ctx.residency is None:
        raise UserError("The residency manager isn't running.")
    _step(ctx, "Load model")
    _step(ctx, "Transcribe")
    settings = transcribe_settings(ctx.residency.defaults(TRANSCRIBER, ctx.progress), str(asset["path"]))
    files = ctx.residency.run(TRANSCRIBER, settings, ctx.job_dir, _report(ctx))
    words = ""
    for item in files:
        path = Path(str(item))
        if path.suffix.lower() in (".txt", ".md", ".srt", ".vtt", ".json") and path.is_file():
            words = path.read_text(errors="replace").strip()
            break
    _step(ctx, "Save")
    note = Path(ctx.job_dir) / "transcript.txt"
    note.write_text(words, encoding="utf-8")
    return [{"kind": "text", "path": str(note), "prompt": words[:2000],
             "params": {"action": "transcribe", "inputs": inputs},
             "meta": {"transcribed": asset["id"], "words": len(words)}}]


def run(job, ctx):
    """Speak each requested line in order while the model remains resident."""
    params = dict(job.get("params") or {})
    if ctx.residency is None:
        raise UserError("The residency manager isn't running.")
    if params.get("action") == "transcribe":
        return _run_transcribe(job, ctx, params)
    form = _form(params)
    model = {"omnivoice": OMNIVOICE, "chatterbox": CHATTERBOX}.get(form["model"]) \
        or QWEN_MODELS[form["mode"]]
    base = ctx.residency.defaults(model, ctx.progress)

    refs = []
    if form["mode"] in ("clone", "dialogue"):
        for asset_id in form["voice_ids"]:
            asset = ctx.db.get_asset(asset_id)
            if asset is None or not Path(str(asset["path"])).is_file():
                raise UserError("One of the voices is no longer in the library.")
            voice = dict((asset.get("meta") or {}).get("voice") or {})
            refs.append({"path": str(asset["path"]), "ref_text": form["reference_text"]
                         if form["mode"] == "clone" and form["reference_text"]
                         else str(voice.get("ref_text") or "")})

    files = []
    for line_index, line in enumerate(form["texts"]):
        for index in range(form["takes"]):
            step = f"Speak take {index + 1}"
            _step(ctx, step, f"Line {line_index + 1}/{len(form['texts'])}")
            seed = form["seed"] + line_index * form["takes"] + index if form["seed"] >= 0 else -1
            take = dict(form, text=line, seed=seed)
            if form["model"] == "omnivoice":
                settings = omnivoice_settings(base, take, refs)
            elif form["model"] == "chatterbox":
                settings = chatterbox_settings(base, take, refs[0]["path"])
            else:
                settings = qwen3_settings(base, take, refs)
            ctx.log(f"running {model} ({form['mode']}, line {line_index + 1}/{len(form['texts'])}, "
                    f"take {index + 1}/{form['takes']}, {settings.get('duration_seconds', 0)}s max)")
            out_dir = Path(ctx.job_dir) / f"line-{line_index + 1:03d}-take-{index + 1}"
            out_dir.mkdir(parents=True, exist_ok=True)
            found = ctx.residency.run(model, settings, out_dir, _report(ctx, index + 1))
            if len(found) != 1:
                raise UserError(f"The runner produced {len(found)} files for line {line_index + 1}; expected one audio output.")
            files.append((line_index, index, as_wav(found[0])))

    _step(ctx, "Post-process")
    speed = 1.0 if form["model"] == "chatterbox" else form["speed"]   # Chatterbox has its own pace key
    processed = postprocess([path for _, _, path in files], speed=speed, denoise=form["denoise"])
    _step(ctx, "Save")

    names = [str((ctx.db.get_asset(item) or {}).get("ingredient_name") or "") for item in form["voice_ids"]]
    reuse = {key: form[key] for key in ("action", "model", "mode", "text", "texts", "language", "instruct", "voice",
                                         "voice_ids", "reference_text", "seed", "duration_seconds", "steps",
                                         "guidance", "speed", "denoise", "takes")}
    reuse["inputs"] = list(form["voice_ids"])
    return [{"kind": "audio", "path": str(path), "prompt": form["texts"][line_index], "params": dict(reuse),
             "meta": {"model": model, "mode": form["mode"], "voices": names,
                      "line_index": line_index, "take_index": take_index,
                      "duration": round(clip_duration(Path(path)), 3),
                      "language": form["language"], "steps": form["steps"], "seed": form["seed"],
                      "speed": form["speed"], "denoise": form["denoise"],
                      "duration_seconds": form["duration_seconds"]}}
            for (line_index, take_index, _), path in zip(files, processed)]
