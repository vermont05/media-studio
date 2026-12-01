#!/usr/bin/env python3
"""Ingredients: name rules, per-box uniqueness, resolve(), /api/ingredients, and mention lineage in jobs.create.

Run from the repo root:  python3 tests/ingredients_test.py
(port 8097 and a temp data dir; kills only the server it started.)
"""
import base64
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
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
sys.path.insert(0, str(ROOT))

from studio import db, ingredients  # noqa: E402
from studio.errors import UserError  # noqa: E402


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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-ingredients-"))
    print(f"== temp dir: {tmp}")
    data_dir = tmp / "data"
    cfg = data_dir / "box.toml"
    data_dir.mkdir()
    cfg.write_text(f'data_dir = "{data_dir}"\nport = {PORT}\n\n'
                   f'[runtimes.fake]\npython = "{sys.executable}"\nrunner = "app/tests/fake_runner.py"\n')

    print("== name rules + resolve() offline")
    assert ingredients.check_name(" Red-Fox ") == "red-fox"
    assert ingredients.check_name("UPPER") == "upper"  # names are stored lowercase
    for bad in ("a b", "Red Fox", "x" * 41, "with_underscore", "", "n@me", "a_b", "x" * 0):
        try:
            ingredients.check_name(bad)
            raise AssertionError(f"check_name accepted {bad!r}")
        except UserError:
            pass
    assert ingredients.check_type("voice") == "voice"
    assert ingredients.check_type("") is None and ingredients.check_type(None) is None  # clearing
    for bad_type in ("bogus", "characters"):
        try:
            ingredients.check_type(bad_type)
            raise AssertionError(f"check_type accepted {bad_type!r}")
        except UserError:
            pass

    db.init(data_dir / "test.sqlite")  # resolve()/check_unique() read the db; fill a throwaway one
    db.insert_asset({"id": "ing-a", "kind": "image", "path": str(tmp / "a.png"), "created": time.time(),
                     "ingredient_name": "red-fox"})
    db.insert_asset({"id": "ing-b", "kind": "image", "path": str(tmp / "b.png"), "created": time.time(),
                     "ingredient_name": "castle"})
    ingredients.check_unique("red-fox", "ing-a")          # same asset: fine
    ingredients.check_unique("RED-FOX ", "ing-a")         # case + spaces: fine
    for clash, other in (("red-fox", "ing-b"), ("RED-FOX", "ing-b"), ("castle", "ing-a")):
        try:
            ingredients.check_unique(clash.lower(), other)  # server-side, check_name lowercases first
            raise AssertionError(f"check_unique accepted the taken name {clash!r} for asset {other}")
        except UserError:
            pass
    cleaned, ids = ingredients.resolve("feed the @Red-Fox near the @castle and keep @nobody")
    assert cleaned == "feed the red-fox near the castle and keep @nobody", cleaned
    assert ids == ["ing-a", "ing-b"], ids
    print(f"== resolve() -> {cleaned!r} + {ids}")
    print("== offline checks OK")

    server_log = open(data_dir / "server.log", "wb")
    proc = subprocess.Popen([sys.executable, "-m", "studio.server", "--config", str(cfg)],
                            cwd=ROOT, stdout=server_log, stderr=subprocess.STDOUT)
    ok = False
    try:
        for _ in range(60):
            time.sleep(0.25)
            status, _ = request("/api/box")
            if status == 200:
                break
        assert status == 200, "the server never answered /api/box"

        ids = []
        for name in ("fox.png", "castle.png"):
            status, body = request("/api/upload", data=PNG, method="POST",
                                   headers={"X-Filename": name, "Content-Type": "application/octet-stream"})
            assert status == 200, f"upload {name} -> {status}: {body[:200]}"
            ids.append(json.loads(body)["asset"]["id"])
        fox, castle = ids

        status, res = post_json(f"/api/assets/{fox}", {"ingredient_name": "Red-Fox", "ingredient_type": "character"})
        assert status == 200, f"patch fox -> {status}: {res}"
        assert res["asset"]["ingredient_name"] == "red-fox" and res["asset"]["ingredient_type"] == "character", res
        print(f"== {fox} is now ingredient red-fox (character)")

        status, res = post_json(f"/api/assets/{castle}", {"ingredient_name": "RED-FOX"})
        assert status == 422 and "red-fox" in res["error"].lower(), f"clash accepted: {status} {res}"
        print(f"== uniqueness enforced: {res['error']}")

        status, res = post_json(f"/api/assets/{castle}", {"ingredient_type": "setting"})
        assert status == 422 and "ingredient_name" in res["error"], f"type-before-name: {status} {res}"

        post_json(f"/api/assets/{castle}", {"ingredient_name": "castle", "ingredient_type": "setting"})

        listing = get_json("/api/ingredients?q=red")["ingredients"]
        assert [item["name"] for item in listing] == ["red-fox"], listing
        assert listing[0]["id"] == fox and listing[0]["kind"] == "image", listing
        assert listing[0]["thumb"] == f"/files/{fox}", listing
        all_listing = get_json("/api/ingredients")["ingredients"]
        assert {item["name"] for item in all_listing} == {"red-fox", "castle"}, all_listing
        print(f"== /api/ingredients: {all_listing}")

        filtered = get_json("/api/assets?ingredients=1")["assets"]
        assert {a["id"] for a in filtered} == {fox, castle}, filtered
        print(f"== /api/assets?ingredients=1 -> {[a['id'] for a in filtered]}")

        status, res = post_json("/api/jobs", {"module": "demo", "action": "make_text",
                                              "text": "walk the @red-fox past the @castle"})
        assert status == 200, f"job create -> {status}: {res}"
        job = res["job"]
        assert job["params"]["prompt"] == "walk the red-fox past the castle", job["params"]
        assert job["params"]["ingredients"] == [fox, castle], job["params"]
        assert job["params"]["inputs"] == [fox, castle], job["params"]
        print(f"== job {job['id']}: params.ingredients={job['params']['ingredients']} "
              f"params.inputs={job['params']['inputs']}")

        for _ in range(120):
            job = get_json(f"/api/jobs/{job['id']}")["job"]
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.25)
        assert job["status"] == "done", f"job ended {job['status']}: {job['error']}"
        out = get_json(f"/api/assets/{job['outputs'][0]}")["asset"]
        assert out["parents"] == [fox, castle], f"lineage is {out['parents']}"
        print(f"== job done; output {out['id']} parents={out['parents']} (mentions became lineage)")

        print("== INGREDIENTS OK")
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
