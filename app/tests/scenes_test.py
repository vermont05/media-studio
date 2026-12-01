#!/usr/bin/env python3
"""Scenes: two ffmpeg-made 1 s clips → scene → export (~2 s mp4 with the clips as parents) → last frame.

Run from the repo root:  python3 tests/scenes_test.py
(port 8097, a temp data dir, ffmpeg on PATH; kills only the server it started.)
"""
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8097
BASE = f"http://127.0.0.1:{PORT}"


def request(path, data=None, headers=None, method=None):
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def get_json(path):
    status, body = request(path)
    assert status == 200, f"GET {path} -> {status}: {body[:200]}"
    return json.loads(body)


def post_json(path, payload):
    status, body = request(path, data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"}, method="POST")
    return status, json.loads(body)


def make_clip(path, color):
    """A 1 s test clip (video + tone) so the export has audio to concatenate."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc2=size=160x120:rate=10:duration=1", "-f", "lavfi", "-i",
           f"anoisesrc=color={color}:duration=1:amplitude=0.2",
           "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-movflags", "+faststart", str(path)]
    subprocess.run(cmd, check=True, capture_output=True)


def ffprobe_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "json", str(path)], check=True, capture_output=True)
    return float(json.loads(out.stdout)["format"]["duration"])


def main():
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("== ffmpeg/ffprobe not on PATH: scenes need them, skipping test")
        return
    tmp = Path(tempfile.mkdtemp(prefix="studio-scenes-"))
    print(f"== temp dir: {tmp}")
    data_dir = tmp / "data"
    data_dir.mkdir()
    cfg = data_dir / "box.toml"
    cfg.write_text(f'data_dir = "{data_dir}"\nport = {PORT}\n')

    clips = [tmp / "clip-a.mp4", tmp / "clip-b.mp4"]
    make_clip(clips[0], "pink")
    make_clip(clips[1], "blue")
    for clip in clips:
        assert 0.7 <= ffprobe_duration(clip) <= 1.6, f"{clip} duration off: {ffprobe_duration(clip)}"
    print(f"== made two 1 s clips: {[c.name for c in clips]}")

    server_log = open(data_dir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(cfg)],
                            cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
    ok = False
    try:
        status = 0
        for _ in range(60):
            time.sleep(0.25)
            status, _ = request("/api/box")
            if status == 200:
                break
        assert status == 200, "the server never answered /api/box"

        ids = []
        for clip in clips:
            status, body = request("/api/upload", data=clip.read_bytes(), method="POST",
                                   headers={"X-Filename": clip.name, "Content-Type": "application/octet-stream"})
            assert status == 200, f"upload {clip.name} -> {status}: {body[:200]}"
            asset = json.loads(body)["asset"]
            assert asset["kind"] == "video", asset
            ids.append(asset["id"])
        clip_a, clip_b = ids
        print(f"== uploaded {clip_a} + {clip_b} as video assets")

        status, res = post_json("/api/scenes", {"name": "Test scene",
                                                "clips": [{"asset": clip_a, "trim_in": 0, "trim_out": 1},
                                                          {"asset": clip_b, "trim_in": 0, "trim_out": 1}]})
        assert status == 200, f"create scene -> {status}: {res}"
        scene = res["scene"]
        scene_id = scene["id"]
        assert len(scene["clips"]) == 2, scene
        print(f"== scene {scene_id} created with {len(scene['clips'])} clips")

        status, res = post_json("/api/scenes", {"name": "Bad", "clips": [{"asset": clip_a}]})
        if status == 200:
            bad_id = res["scene"]["id"]
            status, res = post_json(f"/api/scenes/{bad_id}/export", {})
            assert status == 422, f"export of a 1-clip scene accepted: {status} {res}"
            post_json(f"/api/scenes/{bad_id}/delete", {})
        print("== export needs 2+ clips: enforced")

        # update: drop clip B, keep A, save; then restore both
        status, res = post_json(f"/api/scenes/{scene_id}",
                                {"clips": [{"asset": clip_a, "trim_in": 0.5, "trim_out": 1}]})
        assert status == 200 and len(res["scene"]["clips"]) == 1, res
        status, res = post_json(f"/api/scenes/{scene_id}",
                                {"clips": [{"asset": clip_a, "trim_in": 0, "trim_out": 1},
                                           {"asset": clip_b, "trim_in": 0.25, "trim_out": 1}]})
        assert status == 200 and len(res["scene"]["clips"]) == 2, res
        print("== scene update (reorder/trim) saved")

        status, res = post_json(f"/api/scenes/{scene_id}/export", {})
        assert status == 200, f"export -> {status}: {res}"
        job = res["job"]
        assert job["module"] == "scenes" and job["action"] == "export", job
        print(f"== export queued as job {job['id']}")

        for _ in range(240):
            job = get_json(f"/api/jobs/{job['id']}")["job"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.25)
        assert job["status"] == "done", f"export job ended {job['status']}: {job['error']}"
        assert len(job["outputs"]) == 1, job
        out = get_json(f"/api/assets/{job['outputs'][0]}")["asset"]
        assert out["kind"] == "video", out
        assert out["parents"] == [clip_a, clip_b], f"parents are {out['parents']}"
        duration = ffprobe_duration(Path(out["path"]))
        assert 1.6 <= duration <= 2.6, f"export duration {duration} s, expected ~2 s (1.0 + 0.75 trimmed)"
        print(f"== export {out['id']}: {duration:.2f} s, parents={out['parents']}")

        status, res = post_json("/api/scenes/frame", {"asset": clip_b, "at": "last"})
        assert status == 200, f"last frame -> {status}: {res}"
        frame = get_json(f"/api/assets/{res['asset']}")["asset"]
        assert frame["kind"] == "image", frame
        assert frame["parents"] == [clip_b], frame
        assert Path(frame["path"]).stat().st_size > 0
        print(f"== last frame of {clip_b} -> image {frame['id']} parents={frame['parents']}")

        status, res = post_json("/api/scenes/frame", {"asset": clip_b, "at": "first"})
        assert status == 200, f"first frame -> {status}: {res}"
        first = get_json(f"/api/assets/{res['asset']}")["asset"]
        assert first["kind"] == "image" and first["parents"] == [clip_b], first
        print(f"== first frame of {clip_b} -> image {first['id']}")

        status, res = post_json(f"/api/scenes/{scene_id}/delete", {})
        assert status == 200, f"delete -> {status}: {res}"
        assert get_json("/api/scenes")["scenes"] == [] or all(s["id"] != scene_id for s in get_json("/api/scenes")["scenes"])
        print("== scene deleted")

        print("== SCENES OK")
        ok = True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        server_log.close()
        if not ok:
            print("-- server log --")
            print((data_dir / "server.log").read_text(errors="replace")[-2000:])
        shutil.rmtree(tmp, ignore_errors=True)
        print("== server stopped, temp dir removed")


if __name__ == "__main__":
    main()
