"""Saved voices (the Voice tab's ingredients): audio assets you clone with.

A voice is an audio asset with ingredient_type "voice" and meta.voice =
{ref_text, duration, language, source}. It lives in the library like any other asset, so "deleting"
one clears its ingredient name — the clip file is never touched. ffmpeg does the cuts (a voice can be
made from an audio clip or from a video's soundtrack); OmniVoice clones from the resulting wav.
"""
import json
import shutil
import subprocess
import time
from pathlib import Path

from . import db, ingredients, jobs
from .errors import UserError

MIN_SECONDS = 0.5          # under half a second there is no voice in the clip
MAX_SECONDS = 120.0        # a reference this long is a recording session, not a voice reference
REF_RATE = 24000           # the wav OmniVoice/Whisper get: mono, 24 kHz, 16 bit


def _ffmpeg():
    tool = shutil.which("ffmpeg")
    if not tool:
        raise UserError("ffmpeg isn't on this box, so voices can't be cut from clips.")
    return tool


def clip_duration(path):
    """Clip length in seconds (ffprobe), 0.0 when it can't be read."""
    probe = shutil.which("ffprobe")
    if not probe:
        return 0.0
    try:
        answer = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration",
                                 "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                                capture_output=True, text=True, timeout=30)
        return float((answer.stdout or "0").strip() or 0)
    except (ValueError, OSError, subprocess.SubprocessError):
        return 0.0


def _bounds(asset, start, end):
    """(start, end, seconds) checked against the real clip length; end 0 means "to the end"."""
    total = clip_duration(Path(asset["path"]))
    if total <= 0:
        raise UserError("The clip's length can't be read, so it can't be cut.")
    try:
        start = max(0.0, float(start or 0))
        end = max(0.0, float(end or 0))
    except (TypeError, ValueError):
        raise UserError("The cut points must be numbers of seconds.")
    if start >= total:
        raise UserError(f"The cut starts past the end of the clip ({total:.1f} s).")
    if end and end <= start:
        raise UserError("The cut's end must come after its start (0 ends at the clip's end).")
    stop = end if end and end <= total else total
    seconds = stop - start
    if seconds < MIN_SECONDS:
        raise UserError(f"The cut is {seconds:.1f} s: a voice needs at least {MIN_SECONDS} s of speech.")
    return start, stop, round(seconds, 2)


def _extract(source, target, start, stop):
    """The cut as a plain mono 24 kHz wav: ffmpeg's -t is a duration, so it can't overshoot the clip."""
    command = [_ffmpeg(), "-v", "error", "-y", "-ss", f"{start:.2f}"]
    if stop:
        command += ["-t", f"{stop - start:.2f}"]
    command += ["-i", str(source), "-vn", "-c:a", "pcm_s16le", "-ac", "1", "-ar", str(REF_RATE), str(target)]
    answer = subprocess.run(command, capture_output=True, text=True, timeout=300)
    if answer.returncode or not target.is_file() or target.stat().st_size < 1000:
        raise UserError(f"ffmpeg couldn't cut the voice: {(answer.stderr or '').strip()[-200:] or 'no audio in the clip'}")


def make_voice(config, asset_id, name, ref_text="", start=0, end=0, language=""):
    """Cut a saved voice out of a library clip (audio, or a video's soundtrack)."""
    source = db.get_asset(str(asset_id or ""))
    if source is None:
        raise UserError("No such clip in the library.")
    if source["kind"] not in ("audio", "video"):
        raise UserError("A voice is cut from an audio clip or from a video's soundtrack.")
    path = Path(source["path"])
    if not path.is_file():
        raise UserError("The clip's file is no longer in the library.")
    start, stop, seconds = _bounds(source, start, end)
    slug = ingredients.check_name(name)
    voice_id = f"{jobs.new_id(slug, '-v')}-v"
    if not jobs.SAFE_ID.match(voice_id) or db.get_asset(voice_id) is not None:
        voice_id = f"{jobs.new_id(slug)}-{int(time.time()) % 1000}-v"
    if not jobs.SAFE_ID.match(voice_id):
        raise UserError("That voice name can't be used.")
    ingredients.check_unique(slug, voice_id)
    assets_dir = Path(config["assets_dir"])
    assets_dir.mkdir(parents=True, exist_ok=True)
    target = assets_dir / f"{voice_id}.wav"
    _extract(path, target, start, stop)
    return db.insert_asset({
        "id": voice_id, "kind": "audio", "path": str(target), "created": time.time(),
        "prompt": slug, "params": {"source": source["id"], "voice": slug},
        "parents": [source["id"]], "tags": [], "ingredient_name": slug, "ingredient_type": "voice",
        "meta": {"voice": {"ref_text": str(ref_text or "").strip(), "duration": seconds,
                           "language": str(language or "").strip(), "source": source["id"]}},
    })


def voice_from_output(config, asset_id, name):
    """Save as voice: a spoken line becomes a saved voice (the clip is the output itself)."""
    asset = db.get_asset(str(asset_id or ""))
    if asset is None:
        raise UserError("No such output in the library.")
    if asset["kind"] != "audio":
        raise UserError("Only a spoken audio line can be saved as a voice.")
    slug = ingredients.check_name(name)
    ingredients.check_unique(slug, asset["id"])
    seconds = round(clip_duration(Path(asset["path"])), 2)
    meta = dict(asset.get("meta") or {})
    voice = dict(meta.get("voice") or {})
    voice.update({"ref_text": "", "duration": seconds, "language": "", "source": "output"})
    meta["voice"] = voice
    return db.update_asset(asset["id"], ingredient_name=slug, ingredient_type="voice", meta=meta)


def design_voice(config, body):
    """Generate a sample through the normal queue, then save its output as a clone reference."""
    name = ingredients.check_name(str(body.get("name") or ""))
    ingredients.check_unique(name, "")
    model = str(body.get("model") or "qwen3").strip().lower()
    if model != "qwen3":
        raise UserError("Designed voice samples currently use model qwen3.")
    description = str(body.get("description") or "").strip()
    sample_text = str(body.get("sample_text") or "").strip()
    if not description or not sample_text:
        raise UserError("Design needs description and sample_text.")
    request = {"module": "voice", "action": "speak", "model": model, "mode": "design",
               "description": description, "text": sample_text, "takes": 1,
               "seed": body.get("seed", -1), "language": body.get("language", "English"),
               "allow_duplicate": True}
    job = jobs.create(config, request)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        current = db.get_job(job["id"])
        if current["status"] == "done":
            if not current["outputs"]:
                raise UserError("The designed voice produced no audio.")
            asset = voice_from_output(config, current["outputs"][0], name)
            meta = dict(asset.get("meta") or {})
            meta["voice"] = {"ref_text": sample_text, "duration": round(clip_duration(Path(asset["path"])), 2),
                             "language": str(body.get("language") or "English"), "source": "design",
                             "description": description, "model": model, "seed": body.get("seed", -1)}
            asset = db.update_asset(asset["id"], meta=meta)
            return {"id": asset["id"], "name": name, "kind": "audio", "ref_text": sample_text,
                    "duration": meta["voice"]["duration"]}
        if current["status"] in ("failed", "cancelled"):
            raise UserError(current.get("error") or "The designed voice failed.")
        time.sleep(0.25)
    raise UserError(f"Design is still running; check job {job['id']}.")


def edit_voice(config, asset_id, name=None, ref_text=None, language=None):
    """Rename a voice / fix its transcript. Only the ingredient name and meta.voice change."""
    asset = db.get_asset(str(asset_id or ""))
    if asset is None:
        raise UserError("No such voice.")
    fields = {}
    if name is not None and str(name).strip():
        slug = ingredients.check_name(name)
        ingredients.check_unique(slug, asset["id"])
        fields["ingredient_name"] = slug
    voice = dict((asset.get("meta") or {}).get("voice") or {})
    changed = False
    if ref_text is not None:
        voice["ref_text"] = str(ref_text).strip()
        changed = True
    if language is not None:
        voice["language"] = str(language).strip()
        changed = True
    if changed:
        meta = dict(asset.get("meta") or {})
        meta["voice"] = voice
        fields["meta"] = meta
    if not fields:
        raise UserError("Nothing to change: name, transcript, language.")
    return db.update_asset(asset["id"], **fields)


def remove_voice(asset_id):
    """Un-ingredient a voice: the clip stays in the library, the @name goes away."""
    if db.get_asset(str(asset_id or "")) is None:
        raise UserError("No such voice.")
    return db.update_asset(str(asset_id), ingredient_name=None, ingredient_type=None)


def list_voices():
    """The Voice tab's list, newest first: name, transcript excerpt, length, language, source."""
    rows = []
    for row in db.conn().execute("SELECT * FROM assets WHERE ingredient_type = 'voice' "
                                 "ORDER BY created DESC LIMIT 200"):
        try:
            meta = json.loads(row["meta"]) if row["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        voice = dict(meta.get("voice") or {})
        seconds = voice.get("duration") or 0
        if not seconds:   # voices saved from outputs before lengths were measured: read the file
            seconds = round(clip_duration(Path(row["path"])), 2)
        rows.append({"id": row["id"], "name": row["ingredient_name"], "kind": row["kind"],
                     "ref_text": str(voice.get("ref_text") or ""), "duration": seconds,
                     "language": str(voice.get("language") or ""),
                     "source": str(voice.get("source") or ""), "created": row["created"]})
    return rows
