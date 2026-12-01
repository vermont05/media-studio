#!/usr/bin/env python3
"""The library's creations: lineage groups, the draft rules, keep / restore, and the auto-trash sweep.

Run from the repo root:  python3 tests/lineage_test.py
(no server, no GPU: a temp data dir and the db helpers directly.)
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import db, lineage, server  # noqa: E402
from studio.errors import UserError  # noqa: E402

DAY = 86400.0


ASSETS_DIR = None   # main() points this at the temp library's assets folder


def make_asset(asset_id, kind, created, parents=(), **fields):
    """One asset row in the temp library, with the fields the rules care about.
    Its file lives inside the data folder, like a real one, so the trash sweep can move it."""
    path = Path(fields.pop("path", None) or str(ASSETS_DIR / f"{asset_id}.bin"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    row = {"id": asset_id, "kind": kind, "path": str(path), "created": created,
           "prompt": asset_id, "parents": list(parents), "tags": list(fields.pop("tags", [])),
           "meta": dict(fields.pop("meta", {}))}
    row.update(fields)
    return db.insert_asset(row)


def flags(asset_id):
    """(draft?, drafted_at, group, keep) as the library stores them."""
    meta = db.get_asset(asset_id)["meta"]
    return bool(meta.get("draft")), meta.get("drafted_at"), meta.get("group"), meta.get("keep")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="studio-lineage-"))
    print(f"== temp dir: {tmp}")
    data_dir = tmp / "data"
    data_dir.mkdir()
    db.init(data_dir / "studio.db")
    globals()["ASSETS_DIR"] = data_dir / "assets"
    (data_dir / "assets").mkdir()
    server.config = {"data_dir": str(data_dir)}
    config = {"data_dir": str(data_dir), "library": {"draft_days": 14}}
    base = time.time() - 20 * DAY

    print("== one creation, end to end: picture → edit → edit → mesh → rig → turn")
    make_asset("start", "image", created=base)
    make_asset("edit1", "image", parents=["start"], created=base + 1)
    make_asset("edit2", "image", parents=["edit1"], created=base + 2)
    make_asset("mesh", "mesh", parents=["edit2"], created=base + 3)
    make_asset("rig", "mesh", parents=["mesh"], created=base + 4)
    make_asset("turned", "mesh", parents=["rig"], created=base + 5)
    for asset_id in ("start", "edit1", "edit2", "mesh", "rig", "turned"):
        draft, _, group, _ = flags(asset_id)
        print(f"   {asset_id:8} draft={draft} group={group}")
    assert all(flags(item)[2] == "start" for item in
               ("start", "edit1", "edit2", "mesh", "rig", "turned")), "the whole chain is one creation"
    assert [flags(item)[0] for item in ("start", "edit2", "turned")] == [False, False, False], \
        "the start, the final picture and the current output stay"
    assert [flags(item)[0] for item in ("edit1", "mesh", "rig")] == [True, True, True], \
        "the in-between files are drafts"
    assert all(flags(item)[1] for item in ("edit1", "mesh", "rig")), "a draft knows when it became one"

    print("== never drafted: favorite, ingredient, in a scene, kept")
    make_asset("fav", "image", created=base + 10)
    make_asset("fav-1", "image", parents=["fav"], created=base + 11)
    make_asset("fav-2", "image", parents=["fav-1"], created=base + 12)
    db.update_asset("fav-1", favorite=1)
    make_asset("ing", "image", created=base + 20)
    make_asset("ing-1", "image", parents=["ing"], created=base + 21, ingredient_name="prop-1",
               ingredient_type="prop")
    make_asset("ing-2", "image", parents=["ing-1"], created=base + 22)
    make_asset("scene", "video", created=base + 30)
    make_asset("scene-1", "video", parents=["scene"], created=base + 31)
    make_asset("scene-2", "video", parents=["scene-1"], created=base + 32)
    db.insert_scene({"id": "sc-1", "name": "a scene", "created": time.time(),
                     "clips": [{"asset": "scene-1", "trim_in": 0.0, "trim_out": 0.0}]})
    make_asset("kept", "image", created=base + 40)
    make_asset("kept-1", "image", parents=["kept"], created=base + 41)
    lineage.set_keep("kept-1", True)
    # Re-plan each of these groups: the middle of a chain is normally the draft.
    for group in ("fav", "ing", "scene", "kept"):
        members = lineage.group_assets(group)
        root_id, verdicts = lineage.plan(members)
        lineage.apply(root_id, verdicts, members)
    assert flags("fav-1")[0] is False, "a favorite is never a draft"
    assert flags("ing-1")[0] is False, "a named ingredient is never a draft"
    assert flags("scene-1")[0] is False, "a clip a scene uses is never a draft"
    assert flags("kept-1")[0] is False, "a kept file is never a draft"
    assert flags("ing-1")[2] == "ing", "an ingredient made from a picture stays in that creation, protected"
    assert flags("ing-2")[2] == "ing-2", "a file made with an ingredient keeps its own creation: a reference is not an ancestor"

    print("== a wizard's redraws are drafts from birth; the one sent to Generate stays")
    make_asset("w-start", "image", created=base + 50)
    make_asset("w-redraw1", "image", parents=["w-start"], created=base + 51, tags=["wizard redraw"])
    make_asset("w-redraw2", "image", parents=["w-redraw1"], created=base + 52, tags=["wizard redraw"])
    assert flags("w-redraw1")[0] is True, "a redraw is a draft the moment it lands"
    assert flags("w-redraw2")[0] is False, "the newest one is the creation's current picture: the working picture is not hidden"
    root_id, verdicts = lineage.plan(lineage.group_assets("w-start"))
    assert verdicts["w-redraw1"]["reason"] == "a wizard redraw", "and the rules say why the older one went"
    make_asset("w-mesh", "mesh", parents=["w-redraw2"], created=base + 53)
    print(f"   w-redraw2 after the model: {flags('w-redraw2')}")
    assert flags("w-redraw2")[0] is False, "the picture sent to Generate is the final picture, not a draft"
    assert flags("w-redraw1")[0] is True, "the redraws nobody kept on are drafts"

    print("== a lone asset is its own creation, and stays")
    make_asset("audio", "audio", created=base + 60)
    assert flags("audio") == (False, None, "audio", None), "an upload with no lineage is untouched"

    print("== keep / unkeep")
    lineage.set_keep("edit1", True)
    assert flags("edit1")[0] is False, "keeping a draft lifts it out"
    root_id, verdicts = lineage.plan(lineage.group_assets("start"))
    assert verdicts["edit1"]["reason"] == "kept", "and the rules now say so"
    lineage.set_keep("edit1", False)
    assert flags("edit1")[0] is True, "letting go re-plans, and it is a draft again"

    print("== restore: an older version becomes the current output")
    lineage.restore("mesh")
    assert flags("mesh")[0] is False, "the restored mesh is not a draft"
    assert flags("rig")[0] is True and flags("turned")[0] is True, "the newer meshes it outranks step aside"
    card = lineage.group_card("start")
    assert card["current"] == "mesh", "the card shows the restored mesh as the creation's output"
    assert flags("turned")[1] and flags("rig")[1], "the stepped-aside files start their trash timer now"
    try:
        lineage.restore("edit1")
        raise AssertionError("a picture cannot be a mesh creation's current output")
    except UserError as error:
        print(f"   refused: {error}")
    try:
        lineage.restore("audio")
        raise AssertionError("a lone asset has nothing to restore into")
    except UserError as error:
        print(f"   refused: {error}")
    lineage.restore("turned")
    assert flags("turned")[0] is False and flags("rig")[0] is True, "restoring forward works the same way"

    print("== the listing hides drafts, drafts=1 lists them, grouped=1 is one card per creation")
    plain = [row["id"] for row in db.list_assets(drafts=None, limit=500)]
    with_drafts = [row["id"] for row in db.list_assets(drafts=1, limit=500)]
    assert "mesh" not in plain and "mesh" in with_drafts, "drafts are hidden until asked for"
    assert "turned" in plain, "the current output is listed"
    drafted = {row["id"] for row in db.list_assets(drafts=1, limit=500) if bool(row["meta"].get("draft"))}
    assert set(with_drafts) - set(plain) == drafted, "the hidden ones are exactly the drafts"
    cards = lineage.grouped(limit=100)
    by_group = {card["group"]: card for card in cards}
    print(f"   {len(cards)} cards: " + ", ".join(
        f"{card['group']}({card['kind']},+{card['drafts']})" for card in cards))
    assert by_group["start"]["current"] == "turned" and by_group["start"]["drafts"] == 3, \
        "one card per creation, with its drafts counted"
    assert by_group["start"]["start"] == "start" and by_group["start"]["final"] == "edit2", \
        "the card knows the start picture and the final picture"
    assert by_group["audio"]["drafts"] == 0, "a lone asset is a card of its own"
    assert len([c for c in cards if c["kind"] == "mesh"]) == 2, "the mesh chip shows the mesh creations"
    assert len(lineage.grouped(q="w-redraw1", limit=100)) == 1, "search finds the creation a draft belongs to"
    newest = float(max(card["created"] for card in cards))
    page = lineage.grouped(limit=100, before=newest)
    assert len(page) == len(cards) - 1 and all(float(card["created"]) < newest for card in page), \
        "the cursor pages by the card's own date"

    print("== auto-trash: only old, unkept drafts; the files go to the trash, the record stays")
    old_drafts = {"edit1", "mesh", "w-redraw1"}
    for asset_id in old_drafts:
        meta = db.get_asset(asset_id)["meta"]
        meta["drafted_at"] = time.time() - 20 * DAY
        db.update_asset(asset_id, meta=meta)
    backdated = set(old_drafts)   # the migration check below ignores these three on purpose
    meta = db.get_asset("rig")["meta"]
    meta["drafted_at"] = time.time() - 3 * DAY      # a draft, but only 3 days old
    db.update_asset("rig", meta=meta)
    moved = lineage.trash_drafts(config, lambda asset_id: server.delete_asset(asset_id, keep_row=True))
    print(f"   moved: {sorted(moved)}")
    assert set(moved) == old_drafts, "only the drafts older than draft_days move"
    for asset_id in old_drafts:
        trash = data_dir / "trash" / asset_id
        assert (trash / "asset.json").is_file(), "the record is kept in the trash"
        assert list(trash.glob("*.bin")), "its file moved there"
        assert db.get_asset(asset_id) is not None, "the row stays in the library"
    assert db.get_asset("rig")["meta"].get("drafted_at"), "a young draft is left alone"
    config0 = {"data_dir": str(data_dir), "library": {"draft_days": 0}}
    assert lineage.trash_drafts(config0, lambda asset_id: server.delete_asset(asset_id, keep_row=True)) == [], \
        "draft_days = 0 disables the sweep"

    print("== the migration: groups from the parents alone, applied once, idempotent")
    for row in db.conn().execute("SELECT id, meta FROM assets"):   # play the part of a library that predates all this
        meta = json.loads(row["meta"]) or {}
        for key in ("group", "draft", "drafted_at"):
            meta.pop(key, None)
        db.update_asset(row["id"], meta=meta)
    report = lineage.tidy()
    print("   dry run:")
    for line in report["lines"][:12]:
        print(f"   {line}")
    print(f"   {report['groups']} creations, {report['assets']} assets, {report['lone']} of them alone")
    before = {row["id"]: row["meta"] for row in
              [db._decode(r) for r in db.conn().execute("SELECT id, meta FROM assets")]}
    before_write = time.time()
    first = lineage.tidy(apply_changes=True)
    after = {row["id"]: row["meta"] for row in
             [db._decode(r) for r in db.conn().execute("SELECT id, meta FROM assets")]}
    assert first["written"] == sum(1 for asset_id in before if after[asset_id] != before[asset_id]), \
        "the apply wrote exactly what the plan said"
    second = lineage.tidy(apply_changes=True)
    assert second["written"] == 0, "a second run changes nothing"
    assert second["drafted"] == 0 and second["stamped"] == 0, "and it has nothing left to say"
    stamped_now = [float(after[asset_id]["drafted_at"]) for asset_id in after
                   if after[asset_id] != before[asset_id]
                   and after[asset_id].get("drafted_at") and not before[asset_id].get("drafted_at")]
    assert stamped_now and min(stamped_now) >= before_write, \
        "every drafted_at the migration wrote is 'now': nothing is due for the trash on day one"

    print("== the API shapes the pages read")
    detail = server.group_detail("start")
    assert detail["card"]["current"] == "turned" and detail["draft_days"] == 14
    roles = {item["asset"]["id"]: item["roles"] for item in detail["assets"]}
    print(f"   start roles: {roles}")
    assert roles["turned"] == ["current", "plain"] and roles["start"] == ["start", "plain"]
    assert roles["rig"] == ["draft"] and roles["edit2"] == ["final", "plain"]
    assert detail["assets"][0]["asset"]["id"] == "turned", "newest first"
    assert lineage.draft_days({"data_dir": str(data_dir)}) == 14, "no [library] section: the default 14"
    assert lineage.draft_days({"library": {"draft_days": "3"}}) == 3
    assert lineage.draft_days({"library": {"draft_days": 0}}) == 0

    print("== a re-rig of a drafted model: the child does not inherit the parent's draft flag (2026-11-13)")
    make_asset("rr-pic", "image", created=base + 100)
    make_asset("rr-mesh", "mesh", parents=["rr-pic"], created=base + 101)
    make_asset("rr-rig1", "mesh", parents=["rr-mesh"], created=base + 102, meta={"rigged": True})
    assert flags("rr-mesh")[0] and not flags("rr-rig1")[0], "the first rig supersedes the model"
    parent_meta = dict(db.get_asset("rr-mesh")["meta"])   # the module copies its parent's meta, draft flag included
    make_asset("rr-rig2", "mesh", parents=["rr-mesh"], created=base + 103,
               meta={**parent_meta, "rigged": True, "keep": True})
    assert not flags("rr-rig2")[0], f"the new rig is not born a draft: {db.get_asset('rr-rig2')['meta']}"
    assert flags("rr-rig2")[3] is None, "keep is not inherited either"
    assert flags("rr-rig1")[0], "the new rig is the current output; the old rig steps aside"

    print("== a run's bare Shape, saved just after the textured model, is never the current output (2026-11-13)")
    make_asset("sh-pic", "image", created=base + 200)
    make_asset("sh-model", "mesh", parents=["sh-pic"], created=base + 201, meta={"label": "Pixal3D, PBR texture"})
    make_asset("sh-shape", "mesh", parents=["sh-pic"], created=base + 202, meta={"label": "Shape", "companion": True})
    assert not flags("sh-model")[0], f"the textured model is current: {db.get_asset('sh-model')['meta']}"
    assert flags("sh-shape")[0], "the bare shape is a draft"

    print("== all lineage rules pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
