#!/home/vermont/Wan2GP/.venv/bin/python -I
"""One-time import of EM680's saved voices into a studio box's library.

    scripts/import_em680_voices.py --data data            # this box
    scripts/import_em680_voices.py --data /tmp/xyz/data   # a test box

Reads docs/reference/em680/voices/*.wav (the clips, named by EM680's voice ids) and
docs/reference/em680/voice-voices.json (their names and transcripts), and registers each one as a voice
ingredient (@name) with meta.voice = {ref_text, duration, language, source}. Clips are re-encoded to the
24 kHz mono wav OmniVoice clones from. Nothing is copied out of docs/reference: the reference clips are
read-only inputs, exactly like the turnaround app's files.

The "you promised land i say you do no questi…" voice is EM680's Mr Miyagi clone: its stored
"transcript" is the label "Mr Miyagi.", not what the clip says, so it lands as @mr-miyagi with an empty
transcript (OmniVoice transcribes the reference itself). Re-running is a no-op for voices already present.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import config as config_mod, db, voices as voices_mod  # noqa: E402

REFERENCE = ROOT.parent / "docs" / "reference" / "em680"
# EM680's voice id -> the name it lands as here (its own name is a sentence fragment, not a handle).
RENAME = {"you_promised_land_i_say_you_do_no_questi-21f936": "mr-miyagi"}
# EM680 stored this one's ref_text as a label ("Mr Miyagi."), not as the words the clip says.
LABELS = {"you_promised_land_i_say_you_do_no_questi-21f936": "Mr Miyagi."}


def slug(name):
    return (re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")[:40]) or "voice"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default=str(ROOT / "data"), help="the box's data dir (where studio.db lives)")
    parser.add_argument("--clips", default=str(REFERENCE / "voices"), help="folder of the reference clips")
    parser.add_argument("--voices", default=str(REFERENCE / "voice-voices.json"), help="EM680's saved voices")
    args = parser.parse_args()

    data_dir = Path(args.data).expanduser().resolve()   # absolute: runners read asset paths from their own cwd
    if not data_dir.is_dir():
        sys.exit(f"no such data dir: {data_dir}")
    db.init(str(data_dir / "studio.db"))
    assets_dir = data_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        sys.exit("ffmpeg isn't on this box, so the voices can't be re-encoded.")

    entries = json.loads(Path(args.voices).read_text())
    added, skipped, missing = [], [], []
    for entry in entries:
        voice_id = str(entry.get("id") or "")
        source = Path(args.clips) / f"{voice_id}.wav"
        if not source.is_file():
            missing.append(voice_id)
            continue
        name = RENAME.get(voice_id) or slug(entry.get("name"))
        ref_text = "" if str(entry.get("ref_text") or "").strip() == LABELS.get(voice_id) \
            else str(entry.get("ref_text") or "").strip()
        if db.conn().execute("SELECT 1 FROM assets WHERE lower(ingredient_name) = ? LIMIT 1",
                             (name,)).fetchone():
            skipped.append(name)
            continue
        new_id = f"{name}-{int(time.time() % 100000)}-e"
        target = assets_dir / f"{new_id}.wav"
        answer = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(source), "-vn",
                                 "-c:a", "pcm_s16le", "-ac", "1", "-ar", "24000", str(target)],
                                capture_output=True, text=True, timeout=300)
        if answer.returncode or not target.is_file():
            sys.exit(f"ffmpeg failed on {source.name}: {(answer.stderr or '').strip()[-200:]}")
        seconds = round(voices_mod.clip_duration(target), 2)
        db.insert_asset({
            "id": new_id, "kind": "audio", "path": str(target), "created": time.time(),
            "prompt": name, "params": {"source": "em680", "voice": name},
            "ingredient_name": name, "ingredient_type": "voice",
            "meta": {"voice": {"ref_text": ref_text, "duration": seconds, "language": "", "source": "em680"}},
        })
        added.append(f"@{name} ({seconds}s)")

    print(f"== imported {len(added)} voice(s) into {data_dir}")
    for line in added:
        print(f"   + {line}")
    for name in skipped:
        print(f"   = @{name} already there")
    for voice_id in missing:
        print(f"   ! no clip for {voice_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
