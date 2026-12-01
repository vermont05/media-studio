"""The music module: ACE-Step 1.5 Turbo on the Wan2GP runtime, two takes per song (the way Suno does it).

An idea alone is enough: the language model writes the lyrics, the caption, the tempo and the key, and the
same song sheet is used for both takes (only the seed differs), so the two takes are comparable. If the
language model can't answer, the idea itself is used and the failure is recorded in the asset's meta.

Cover is real in WanGP: ACE-Step 1.5 takes source audio through audio_prompt_type "A" (audio_guide + the
source lyrics). There is no continuation/extend mode in the handler, so this module has no extend action.
"""
import shutil
import subprocess
from pathlib import Path

from studio import llm
from studio.errors import UserError

MODEL = "ace_step_v1_5_turbo_lm_1_7b"
LENGTHS = {"30 s": 30, "1 min": 60, "2 min": 120, "3 min": 180}
MAX_IDEA = 400
SONG_SYS = (
    "You are a songwriting assistant for the ACE-Step 1.5 music model. From the user's idea, answer with "
    "ONLY a JSON object with these keys:\n"
    "title: a short song title.\n"
    "caption: a music caption — genre, instruments, tempo feel, mood, and the lead voice named plainly "
    "(for example 'female vocals'); one or two sentences, comma separated, no lyrics in it.\n"
    "lyrics: the lyrics as ACE-Step formats them: each section tag on its own line ([Verse], [Chorus], "
    "optional [Intro]/[Bridge]/[Outro]), sections separated by blank lines, short lines of 6-10 syllables. "
    "For an instrumental song, lyrics must be exactly [Instrumental].\n"
    "bpm: an integer 30-300.\n"
    "keyscale: like 'C major' or 'F# minor'.\n"
    "No prose, no markdown fences, nothing outside the JSON object."
)


def _form(body):
    """The song request, validated, with the length mapped to ACE-Step's duration_seconds."""
    idea = str(body.get("idea") or "").strip()
    if not idea:
        raise UserError("Give a song idea first.")
    if len(idea) > MAX_IDEA:
        raise UserError(f"Keep the idea under {MAX_IDEA} characters.")
    length = str(body.get("length") or "2 min")
    if length not in LENGTHS:
        raise UserError("Length is one of: 30 s, 1 min, 2 min, 3 min.")
    try:
        seed = int(body.get("seed") if body.get("seed") not in (None, "") else -1)
    except (TypeError, ValueError):
        raise UserError("The seed must be a whole number (-1 picks a random one).")
    return {"idea": idea, "length": length, "duration_seconds": LENGTHS[length],
            "instrumental": bool(body.get("instrumental")),
            "lyrics": str(body.get("lyrics") or "").strip(),
            "caption": str(body.get("caption") or "").strip(),
            "seed": seed}


def create(action, body, ctx):
    """song needs an idea; cover needs an idea plus exactly one audio asset (the source)."""
    if action not in ("song", "cover"):
        raise UserError(f"music has no action {action}.")
    form = _form(body)
    form["action"] = action
    inputs = list(body.get("inputs") or [])
    if action == "cover":
        if len(inputs) != 1:
            raise UserError("Cover takes exactly one audio asset (the source).")
        asset = ctx.db.get_asset(inputs[0])
        if asset is None or asset["kind"] != "audio":
            raise UserError("Cover needs an audio asset.")
    form["inputs"] = inputs
    return form


def _song_sheet(form, ctx):
    """The song the two takes share: the user's own lyrics/caption win, the LLM fills the rest."""
    lyrics, caption = form["lyrics"], form["caption"]
    note = ""
    if lyrics and caption:
        return {"title": form["idea"][:60], "caption": caption, "lyrics": lyrics,
                "bpm": None, "keyscale": None, "note": note, "source": "user"}
    user = f"Idea: {form['idea']}\nInstrumental: {'yes' if form['instrumental'] else 'no'}"
    user += f"\nTarget length: {form['duration_seconds']} seconds."
    if caption:
        user += f"\nUse this music caption as-is: {caption}"
    if lyrics:
        user += "\nUse these lyrics as-is (keep them exactly): \n" + lyrics
    try:
        song = llm.complete_json(SONG_SYS, user)
        lyrics = str(song.get("lyrics") or "").strip() or lyrics
        caption = str(song.get("caption") or "").strip() or caption
        if not lyrics:
            raise UserError("the song writer returned no lyrics")
        bpm = song.get("bpm")
        return {"title": str(song.get("title") or form["idea"])[:80], "caption": caption, "lyrics": lyrics,
                "bpm": int(bpm) if bpm not in (None, "") else None,
                "keyscale": str(song.get("keyscale") or "").strip() or None,
                "note": "", "source": "llm"}
    except Exception as error:  # the idea itself is enough for a take: never lose the request over the writer
        ctx.log(f"song writer skipped: {error}")
        note = f"song writer skipped: {type(error).__name__}: {error}"
        lyrics = lyrics or (f"[Verse]\n{form['idea']}" if not form["instrumental"] else "[Instrumental]")
        return {"title": form["idea"][:80], "caption": caption or form["idea"], "lyrics": lyrics,
                "bpm": None, "keyscale": None, "note": note, "source": "idea"}


def _report(ctx, take, stage, fraction):
    """Route the runner's progress: residency's load lines belong to "Load model" (jobs.py maps
    "loading:"/"warm" there), the take's own lines to its "Take n" step."""
    stage = str(stage)
    if stage == "warm" or stage.startswith("loading:"):
        ctx.progress(stage, fraction)
    elif ctx.step is not None:
        ctx.step(f"Take {take}", stage, (take - 1 + fraction) / 2)
    else:
        ctx.progress(f"take {take}: {stage}", (take - 1 + fraction) / 2)


def mp3_sibling(path):
    """A 320 kb/s MP3 beside a finished WAV, when ffmpeg exists: the library plays the MP3 (6 MB per
    30 s WAV is heavy), and the WAV stays reachable as the asset's meta.master."""
    source = Path(str(path))
    if source.suffix.lower() != ".wav":
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    target = source.with_suffix(".mp3")
    answer = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(source), "-b:a", "320k", str(target)],
                            capture_output=True, text=True, timeout=300)
    if answer.returncode != 0 or not target.is_file():
        target.unlink(missing_ok=True)
        return None
    return target


def run(job, ctx):
    """Two takes of the same song sheet, one WanGP task each; the model stays resident between them."""
    params = dict(job.get("params") or {})
    if ctx.residency is None:
        raise UserError("The residency manager isn't running.")
    action = str(params.get("action") or "song")
    if ctx.step is not None:
        ctx.step("Write lyrics")
    sheet = _song_sheet(params, ctx)
    source = None
    if action == "cover":
        inputs = list(params.get("inputs") or [])
        asset = ctx.db.get_asset(inputs[0]) if inputs else None
        if asset is None or not Path(str(asset["path"])).is_file():
            raise UserError("The source audio is no longer in the library.")
        source = str(asset["path"])

    base = dict(ctx.residency.defaults(MODEL, ctx.progress))   # WanGP's own ACE-Step defaults are the base
    base.update({
        "model_type": MODEL,
        "prompt": sheet["lyrics"],               # ACE-Step: prompt is the lyrics
        "alt_prompt": sheet["caption"],          # ... and alt_prompt is the music caption
        "duration_seconds": int(params.get("duration_seconds") or 120),
        "audio_prompt_type": "A" if source else "",   # A = cover of audio_guide
        "audio_scale": 0.5,
        "repeat_generation": 1,
    })
    if source:
        base["audio_guide"] = source
    custom = dict(base.get("custom_settings") or {})
    if sheet["bpm"]:
        custom["bpm"] = sheet["bpm"]
    if sheet["keyscale"]:
        custom["keyscale"] = sheet["keyscale"]
    if custom:
        base["custom_settings"] = custom

    seed = int(params.get("seed") if params.get("seed") is not None else -1)
    reuse = {key: params.get(key) for key in ("action", "idea", "length", "instrumental", "lyrics", "caption", "seed")}
    reuse["inputs"] = list(params.get("inputs") or [])

    outputs = []
    for take in (1, 2):
        settings = dict(base)
        settings["seed"] = -1 if seed < 0 else seed + (take - 1)
        ctx.log(f"take {take} of '{sheet['title']}' ({base['duration_seconds']}s)")
        if ctx.step is not None:
            ctx.step(f"Take {take}")
        ctx.progress(f"take {take}", (take - 1) / 2)
        files = ctx.residency.run(MODEL, settings, ctx.job_dir,
                                  lambda stage, fraction, take=take: _report(ctx, take, stage, fraction))
        if not files:
            raise UserError(f"Take {take} produced no audio.")
        for path in files:
            meta = {"song": {"title": sheet["title"], "caption": sheet["caption"],
                             "lyrics": sheet["lyrics"], "bpm": sheet["bpm"], "keyscale": sheet["keyscale"]},
                    "take": take, "model": MODEL, "action": action,
                    "seed": settings["seed"], "duration_seconds": base["duration_seconds"],
                    "written_by": sheet["source"], "note": sheet["note"]}
            wav = Path(str(path))
            mp3 = mp3_sibling(wav)
            if mp3 is not None:  # the MP3 is the asset; the WAV lands beside it as meta.master
                master_name = f"{job['id']}-{len(outputs)}.wav"
                assets_dir = Path(ctx.config["assets_dir"])
                assets_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(wav), assets_dir / master_name)
                meta["master"] = {"file": master_name, "bytes": wav.stat().st_size}
                outputs.append({"kind": "audio", "path": str(mp3), "prompt": sheet["lyrics"],
                                "params": dict(reuse), "meta": meta})
            else:
                outputs.append({"kind": "audio", "path": str(path), "prompt": sheet["lyrics"],
                                "params": dict(reuse), "meta": meta})
    if ctx.step is not None:
        ctx.step("Save")
    return outputs
