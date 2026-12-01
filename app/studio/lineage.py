"""The library's creations: the assets one picture and its models are connected through.

A *creation* is the connected set of assets linked by their parents, rooted at the asset in it that has no
parent of its own. Every asset in it carries meta.group = the root's id, so a group is one LIKE away.

meta.draft / meta.drafted_at mark what is in between — the wizard's redraws, the rejected seeds, the mesh a
rig replaced: hidden in the library, and moved to the trash once they are draft_days days old.
meta.keep is the user's pin: a kept asset is never drafted and never trashed.

plan() is the whole rule set in one function: the insert hook, the migration and restore all use it, so the
library never has two answers to "what is a draft".
"""
import json
import threading
import time

from . import db
from .errors import UserError

REDRAW_TAGS = ("wizard redraw", "redraw")   # a wizard's redrawn picture: a draft from birth
KIND_TRASHABLE = ("image", "mesh", "text", "file", "audio")  # a video a scene's clips are cut from stays put


def meta_of(asset):
    """The asset's meta as a dict (never None), the way every module reads it."""
    return dict(asset.get("meta") or {})


def scene_asset_ids():
    """Every asset id a scene's clips use: a scene is built from these, so they are never drafted."""
    ids = set()
    for row in db.conn().execute("SELECT clips FROM scenes"):
        try:
            clips = json.loads(row["clips"] or "[]")
        except (ValueError, TypeError):
            clips = []
        for clip in clips:
            if isinstance(clip, dict) and clip.get("asset"):
                ids.add(str(clip["asset"]))
    return ids


def exempt(asset, scene_ids=()):
    """Why this asset can never be a draft ('' when it can): a favourite, a named ingredient, a clip a scene
    uses, a file the user kept. These are the ones the library must never hide, in any module."""
    if asset.get("favorite"):
        return "favorite"
    if asset.get("ingredient_name"):
        return "ingredient"
    if asset.get("id") in scene_ids:
        return "in a scene"
    if meta_of(asset).get("keep"):
        return "kept"
    return ""


def is_redraw(asset):
    """A wizard's redraw (T16): a working picture, a draft from birth — the one the user sends to Generate
    is kept by being the group's final picture, not by this rule."""
    return bool(set(asset.get("tags") or []) & set(REDRAW_TAGS))


def lineage_edges(assets, scene_ids=None):
    """(by_id, children) over the parents that are lineage edges. A named ingredient and a clip a scene uses
    are references, not ancestry: they keep their own group, so @mentions and scene exports can't weld
    unrelated creations into one group."""
    scene_ids = scene_asset_ids() if scene_ids is None else set(scene_ids)
    by_id = {asset["id"]: asset for asset in assets}
    children = {}
    for asset in assets:
        for parent in asset.get("parents") or []:
            node = by_id.get(parent)
            if node is None or exempt(node, scene_ids):
                continue
            children.setdefault(node["id"], []).append(asset)
    return by_id, children


def group_root(assets, scene_ids=None):
    """The creation's root: the oldest asset in the set with no parent inside the set."""
    scene_ids = scene_asset_ids() if scene_ids is None else set(scene_ids)
    by_id, _ = lineage_edges(assets, scene_ids)
    roots = [a for a in assets if not [p for p in (a.get("parents") or [])
                                       if p in by_id and not exempt(by_id[p], scene_ids)]]
    pool = roots or list(assets)
    if not pool:
        return None
    return min(pool, key=lambda a: (float(a.get("created") or 0), a["id"]))["id"]


def superseded(asset, children):
    """Is this asset's own kind replaced further up the chain: the mesh a rig was made from, the picture an
    edit was made from, the mesh a turn re-exported? That is why it becomes a draft."""
    stack = list(children.get(asset["id"], []))
    seen = set()
    while stack:
        node = stack.pop()
        if node["id"] in seen:
            continue
        seen.add(node["id"])
        if node.get("kind") == asset.get("kind"):
            return True
        stack.extend(children.get(node["id"], []))
    return False


def final_picture(current, by_id):
    """The picture the current model was made from. Walking a mesh chain up through its same-kind parents
    (the rig, the turned copy) lands on the picture the model was generated from."""
    node = current
    seen = set()
    while node is not None and node["id"] not in seen:
        seen.add(node["id"])
        parents = [by_id[p] for p in (node.get("parents") or []) if p in by_id]
        pictures = [p for p in parents if p.get("kind") == "image"]
        if pictures:
            return max(pictures, key=lambda p: (float(p.get("created") or 0), p["id"]))["id"]
        same = [p for p in parents if p.get("kind") == node.get("kind")]
        node = max(same, key=lambda p: (float(p.get("created") or 0), p["id"])) if same else None
    return None


def plan(assets, scene_ids=None):
    """The draft rules for one creation, as (root id, {asset id: {"draft": bool, "reason": str}}).

    What stays: every exempt asset (favourite, ingredient, in a scene, kept), the root (the start), the
    current output — the newest asset of the creation's final kind that isn't already a draft (a mesh when
    the group has one, else whatever kind the newest asset is) — and the picture the current model was made
    from. Everything else is a draft; the reason says why.
    """
    scene_ids = scene_asset_ids() if scene_ids is None else set(scene_ids)
    if not assets:
        return None, {}
    assets = sorted(assets, key=lambda a: (float(a.get("created") or 0), a["id"]))
    by_id, children = lineage_edges(assets, scene_ids)
    root_id = group_root(assets, scene_ids)
    kinds = {asset.get("kind") for asset in assets}
    final_kind = "mesh" if "mesh" in kinds else assets[-1].get("kind")
    # A companion is a side output a module saves next to its real result (the turnaround run's bare "Shape" mesh,
    # saved a moment after the textured model): it is never the current output while a real one stands.
    def companion(a):
        meta = meta_of(a)
        return bool(meta.get("companion")) or str(meta.get("label") or "").strip().lower() == "shape"
    candidates = [a for a in assets if a.get("kind") == final_kind]
    real = [a for a in candidates if not companion(a)] or candidates
    current = next((a for a in reversed(real) if not meta_of(a).get("draft")), None)
    current = current or (real[-1] if real else assets[-1])
    final_id = final_picture(current, by_id) if current.get("kind") == "mesh" else None

    verdicts = {}
    for asset in assets:
        asset_id = asset["id"]
        why = exempt(asset, scene_ids)
        if why:
            verdicts[asset_id] = {"draft": False, "reason": why}
        elif asset_id == current["id"]:
            verdicts[asset_id] = {"draft": False, "reason": "the current output"}
        elif asset_id == root_id:
            verdicts[asset_id] = {"draft": False, "reason": "the start"}
        elif asset_id == final_id:
            verdicts[asset_id] = {"draft": False, "reason": "the picture the model was made from"}
        elif is_redraw(asset):
            verdicts[asset_id] = {"draft": True, "reason": "a wizard redraw"}
        elif superseded(asset, children):
            verdicts[asset_id] = {"draft": True, "reason": "superseded"}
        else:
            verdicts[asset_id] = {"draft": True, "reason": "in-between"}
    return root_id, verdicts


def apply(root_id, verdicts, assets, now=None):
    """Write the plan's group/draft/drafted_at into the assets that differ from it.
    It never touches meta.keep, meta.parent, or any file — flags only, and only where they changed."""
    now = time.time() if now is None else float(now)
    changed = []
    for asset in assets:
        verdict = verdicts.get(asset["id"])
        if verdict is None:
            continue
        meta = meta_of(asset)
        want = bool(verdict["draft"])
        updated = dict(meta)
        updated["group"] = root_id
        if bool(updated.get("draft")) != want:
            updated["draft"] = want
            updated["drafted_at"] = now if want else None
        if updated != meta:
            db.update_asset(asset["id"], meta=updated)
            changed.append(asset["id"])
    return changed


def group_assets(root_id):
    """Every asset of one creation, oldest first (meta.group is the root's id, stored on each asset)."""
    rows = [db._decode(row) for row in
            db.conn().execute('SELECT * FROM assets WHERE meta LIKE ? ORDER BY created ASC',
                              (f'%"group": "{root_id}"%',))]
    return [row for row in rows if meta_of(row).get("group") == root_id]


def all_groups():
    """Every asset grouped by its creation: {root id: [assets oldest first]}; an ungrouped asset is its own group."""
    groups = {}
    for row in db.conn().execute("SELECT * FROM assets ORDER BY created ASC"):
        asset = db._decode(row)
        root_id = meta_of(asset).get("group") or asset["id"]
        groups.setdefault(root_id, []).append(asset)
    return groups


def merge_groups(parents):
    """The groups a new asset's parents belong to (an exempt parent keeps its own group: a reference, not an
    ancestor). More than one means the new asset welds them — a mesh made from two pictures is one creation."""
    scene_ids = scene_asset_ids()
    roots = []
    if parents:
        placeholders = ",".join("?" * len(parents))
        rows = [db._decode(row) for row in
                db.conn().execute(f"SELECT * FROM assets WHERE id IN ({placeholders})", list(parents))]
        for row in rows:
            if exempt(row, scene_ids):
                continue
            root_id = meta_of(row).get("group") or row["id"]
            if root_id not in roots:
                roots.append(root_id)
    return roots


def on_insert(asset):
    """db.insert_asset's hook: give the new asset its group and its draft flags, and re-plan the creation
    around it (the mesh that lands makes the picture it came from the final one, the rig supersedes its
    mesh). The caller's own meta keys are kept; group/draft/drafted_at are ours. Idempotent: a second pass
    writes nothing."""
    # A module often builds its new asset's meta from its parent's ({**parent["meta"], ...}), which copies the parent's
    # draft / keep / restored flags too: a rig made from a drafted model was then born a draft, and the creation kept
    # showing the old rig. Those flags belong to the asset they were set on, never to its children: a new asset starts
    # without them, and the plan below decides.
    inherited = {"draft", "drafted_at", "keep", "restored"} & set(meta_of(asset))
    if inherited:
        meta = {key: value for key, value in meta_of(asset).items() if key not in inherited}
        db.update_asset(asset["id"], meta=meta)
        asset = db.get_asset(asset["id"])
    parents = [p for p in (asset.get("parents") or []) if isinstance(p, str)]
    members = {asset["id"]: asset}
    for root_id in merge_groups(parents):
        for item in group_assets(root_id):
            members.setdefault(item["id"], item)
    members = sorted(members.values(), key=lambda a: (float(a.get("created") or 0), a["id"]))
    root_id, verdicts = plan(members, scene_asset_ids())
    apply(root_id, verdicts, members)
    return db.get_asset(asset["id"])


def set_keep(asset_id, keep):
    """POST /api/assets/<id>/keep: pin an asset (never drafted, never trashed) or let it go.
    Unpinning re-plans, so the rules decide where it lands."""
    asset = db.get_asset(str(asset_id or ""))
    if asset is None:
        raise UserError("That item is already gone.")
    meta = meta_of(asset)
    meta["keep"] = bool(keep)
    if keep:
        meta["draft"] = False
        meta["drafted_at"] = None
    db.update_asset(asset_id, meta=meta)
    asset = db.get_asset(asset_id)
    root_id = meta_of(asset).get("group")
    if root_id:
        members = group_assets(root_id)
        plan_root, verdicts = plan(members)
        apply(plan_root or root_id, verdicts, members)
    return db.get_asset(asset_id)


def restore(asset_id):
    """POST /api/assets/<id>/restore: make a draft the creation's current output again.
    The one it replaces becomes a draft, stamped now, so the trash timer starts from this choice."""
    now = time.time()
    asset = db.get_asset(str(asset_id or ""))
    if asset is None:
        raise UserError("That item is already gone.")
    root_id = meta_of(asset).get("group") or asset["id"]
    members = group_assets(root_id)
    scene_ids = scene_asset_ids()
    card = group_card(root_id, scene_ids, members=members)
    if card["current"] == asset["id"] and not bool(meta_of(asset).get("draft")):
        raise UserError("This item is already the creation's current output.")
    final_kind = card["kind"]
    if asset.get("kind") != final_kind:
        raise UserError(f"Only a {final_kind} can be this creation's current output.")
    meta = meta_of(asset)
    meta["draft"] = False
    meta["drafted_at"] = None
    meta["restored"] = now
    db.update_asset(asset_id, meta=meta)
    for item in members:   # the outputs of its kind it outranks step aside
        if item["id"] == asset["id"] or item.get("kind") != final_kind:
            continue
        if float(item.get("created") or 0) <= float(asset.get("created") or 0):
            continue
        if exempt(item, scene_ids):
            continue
        item_meta = meta_of(item)
        if not bool(item_meta.get("draft")):
            item_meta["draft"] = True
            item_meta["drafted_at"] = now
            db.update_asset(item["id"], meta=item_meta)
    members = group_assets(root_id)
    root2, verdicts = plan(members, scene_ids)   # the rest of the creation follows the new current output
    apply(root2 or root_id, verdicts, members, now)
    return db.get_asset(asset_id)


def components(assets=None, scene_ids=None):
    """The creations as the parents alone describe them: the connected sets of assets linked by their lineage
    edges, ignoring any meta.group. The migration reads the past through this (nothing is stamped yet);
    the insert hook never needs it, a new asset only ever joins its parents' groups."""
    scene_ids = scene_asset_ids() if scene_ids is None else set(scene_ids)
    if assets is None:
        assets = [db._decode(row) for row in db.conn().execute("SELECT * FROM assets ORDER BY created ASC")]
    by_id, _ = lineage_edges(assets, scene_ids)
    up = {asset["id"]: asset["id"] for asset in assets}

    def find(node):
        while up[node] != node:
            up[node] = up[up[node]]
            node = up[node]
        return node

    for asset in assets:
        for parent in asset.get("parents") or []:
            node = by_id.get(parent)
            if node is None or exempt(node, scene_ids):
                continue
            left, right = find(asset["id"]), find(node["id"])
            if left != right:
                up[left] = right
    groups = {}
    for asset in assets:
        groups.setdefault(find(asset["id"]), []).append(asset)
    return list(groups.values())


def tidy(apply_changes=False, now=None):
    """tools/library_tidy.py's engine: group every asset by the creation its parents describe, and say what
    would become a draft and why. --apply only writes meta.group / meta.draft / meta.drafted_at (drafted_at
    is now, so nothing is due for the trash for draft_days days). No file is ever moved."""
    now = time.time() if now is None else float(now)
    scene_ids = scene_asset_ids()
    groups = sorted(components(scene_ids=scene_ids),
                    key=lambda members: min(float(a.get("created") or 0) for a in members))
    lines, drafted, stamped, written = [], 0, 0, 0
    lone = 0
    for members in groups:
        root_id, verdicts = plan(members, scene_ids)
        before = {asset["id"]: meta_of(asset) for asset in members}
        if apply_changes:
            written += len(apply(root_id, verdicts, members, now))
        for asset in members:
            meta = before[asset["id"]]
            verdict = verdicts[asset["id"]]
            stamp = "" if meta.get("group") == root_id else f"  group -> {root_id}"
            if len(members) == 1 and not verdict["draft"]:
                lone += 1   # a creation of one: its group stamp is its own id, nothing to say about it
                continue
            lines.append(f"  {'draft' if verdict['draft'] else 'keep '}  {asset['id']}  "
                         f"({asset.get('kind')})  {verdict['reason']}{stamp}")
            if verdict["draft"] and not bool(meta.get("draft")):
                drafted += 1
            if stamp:
                stamped += 1
        if len(members) > 1:
            lines.append(f"  -- {len(members)} asset(s) in this creation")
    return {"lines": lines, "groups": len(groups), "lone": lone, "drafted": drafted,
            "stamped": stamped, "written": written, "assets": sum(len(m) for m in groups)}


def draft_days(config):
    """[library] draft_days: how long a draft may sit before the sweep moves it to the trash; 0 disables it."""
    section = config.get("library") or {}
    try:
        return max(0, int(section.get("draft_days", 14)))
    except (TypeError, ValueError):
        return 14


def trash_drafts(config, delete_asset, now=None):
    """The sweep: drafts older than draft_days days are moved to the trash with the library's own delete
    (files to data/trash/<id>/, the record kept in asset.json). Kept, favourited, ingredient and in-scene
    assets are never touched; draft_days = 0 disables it. delete_asset is the server's own code."""
    days = draft_days(config)
    if days <= 0:
        print("library: auto-trash is off ([library] draft_days = 0)", flush=True)
        return []
    now = time.time() if now is None else float(now)
    cutoff = now - days * 86400.0
    scene_ids = scene_asset_ids()
    moved = []
    for members in all_groups().values():
        for asset in members:
            meta = meta_of(asset)
            stamped = meta.get("drafted_at")
            if not bool(meta.get("draft")) or stamped is None:
                continue
            if float(stamped) > cutoff:
                continue
            if exempt(asset, scene_ids) or asset.get("kind") not in KIND_TRASHABLE:
                continue
            try:
                delete_asset(asset["id"])
            except Exception as error:   # one bad file must not stop the sweep
                print(f"library: the draft {asset['id']} stayed ({error})", flush=True)
                continue
            moved.append(asset["id"])
            print(f"library: trashed the draft {asset['id']} ({asset.get('kind')}, drafted "
                  f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(float(stamped)))})", flush=True)
    if moved:
        print(f"library: auto-trash moved {len(moved)} draft(s) older than {days} day(s)", flush=True)
    return moved


def start(config, delete_asset):
    """The sweep's thread: once at startup, then every 6 hours — the same shape as thumbnails and posters."""
    def loop():
        while True:
            try:
                trash_drafts(config, delete_asset)
            except Exception as error:
                print(f"library: the draft sweep stopped ({type(error).__name__}: {error})", flush=True)
            time.sleep(6 * 3600.0)

    threading.Thread(target=loop, daemon=True, name="draft-sweep").start()


def group_card(root_id, scene_ids=None, members=None):
    """One creation as the library's card: the start picture, the final picture, the current output, and
    how many drafts are tucked behind it. The T19 flow keys (badge / engine / stopped / furthest / humanoid)
    come off step_state, so a Mesh card can say where its creation stopped without asking for more calls."""
    scene_ids = scene_asset_ids() if scene_ids is None else set(scene_ids)
    members = group_assets(root_id) if members is None else sorted(
        members, key=lambda a: (float(a.get("created") or 0), a["id"]))
    if not members:
        return None
    root_id, verdicts = plan(members, scene_ids)
    by_id = {item["id"]: item for item in members}
    final_kind = "mesh" if any(i.get("kind") == "mesh" for i in members) else members[-1].get("kind")
    current = next((a for a in reversed(members) if a.get("kind") == final_kind and not meta_of(a).get("draft")),
                   members[-1])
    final_id = final_picture(current, by_id) if current.get("kind") == "mesh" else None
    start = by_id.get(root_id)
    kept = [item for item in members if not bool(meta_of(item).get("draft"))]
    flow = step_state(members)
    return {"group": root_id, "kind": current.get("kind"), "created": current.get("created"),
            "start": start["id"] if start else None, "final": final_id, "current": current["id"],
            "asset": current, "start_asset": start, "final_asset": by_id.get(final_id),
            "drafts": len(members) - len(kept), "members": len(members),
            "favorite": any(bool(item.get("favorite")) for item in members),
            "ingredient": any(bool(item.get("ingredient_name")) for item in members),
            "badge": flow["badge"], "engine": flow["engine"], "stopped": flow["stopped"],
            "furthest": flow["furthest"], "humanoid": flow["humanoid"]}


def grouped(limit=60, before=None, kind=None, q=None, favorite=None, ingredients=None, project=None):
    """?grouped=1: one card per creation, newest creation first (the grid's default view).
    kind is the card's own kind (a mesh creation under the mesh chip); q, favorite and ingredients match
    anywhere in the creation, so a search still finds the card it belongs to. before is the cards' cursor."""
    rows = [db._decode(row) for row in db.conn().execute("SELECT * FROM assets ORDER BY created DESC LIMIT 4000")]
    scene_ids = scene_asset_ids()
    members = {}
    for asset in rows:
        members.setdefault(meta_of(asset).get("group") or asset["id"], []).append(asset)
    needle = str(q).lower() if q else ""
    cards = []
    for root_id, items in members.items():
        card = group_card(root_id, scene_ids, members=items)
        if card is None:
            continue
        if kind and card["kind"] != kind:
            continue
        if project and not any(item.get("project") == project for item in items):
            continue
        if favorite and not card["favorite"]:
            continue
        if ingredients and not card["ingredient"]:
            continue
        if needle and not [item for item in items if _searchable(item).find(needle) >= 0]:
            continue
        cards.append(card)
    cards.sort(key=lambda card: (float(card.get("created") or 0), card["group"]), reverse=True)
    if before is not None:
        cards = [card for card in cards if float(card.get("created") or 0) < float(before)]
    return cards[:max(1, int(limit))]


def _searchable(asset):
    """What the search box can find on an asset: the same fields the flat grid searches (db.list_assets)."""
    return " ".join([str(asset.get("prompt") or ""), str(asset.get("tags") or []),
                     str(asset.get("ingredient_name") or ""), str(asset.get("id") or ""),
                     str(asset.get("params") or "")]).lower()


# ---------- the stepper's step state (T19) ----------

STEP_TITLES = ("Start", "Picture", "Model", "Rig", "Animate")
ACTIVE_JOB_STATES = ("queued", "running", "waiting", "reviewed")
# The step whose card shows a job's progress: the step the job's result fills. A rig shows inside Animate
# because the task says so — pressing Next: Rig opens the Animate step in its working state.
JOB_STEP = {"generate": 2, "analyze": 2, "redraw": 2, "from_sheet": 3, "after_pose_review": 3,
            "from_image": 3, "from_views": 3, "retexture": 3, "autorig": 5, "rig_markers": 5,
            "export_clips": 5}


def picture_note(asset):
    """One line on a picture version, as the stepper collapses its Picture step with it."""
    meta = meta_of(asset)
    labels = (asset.get("params") or {}).get("labels") or {}
    views = len([label for label in labels.values() if label != "skip"])
    if meta.get("view") == "threequarter":
        head = "¾ view"
    elif views > 1:
        head = f"{views}-view sheet"
    elif str(meta.get("label") or "") == "sheet":
        head = "4-view sheet"
    elif views == 1:
        head = "one figure"
    else:
        head = "one picture"
    if meta.get("posed") or "A-pose" in str(meta.get("label") or ""):
        return f"{head} · A-pose"
    return head


def engine_note(asset):
    """The 3D method a model was made with, as the UI spells it. meta.engine is the run's resolved answer
    (stamped at import); params.engine is the request, "auto" until a run resolves it."""
    meta = meta_of(asset)
    engine = str(meta.get("engine") or (asset.get("params") or {}).get("engine") or "")
    if engine == "multiview":
        return "Hunyuan MV"
    if engine == "pixal3d":
        return "Pixal3D"
    if engine == "hunyuan":
        return "Hunyuan 3D"
    if engine == "trellis":
        return "TRELLIS"
    return "Uploaded"


def job_step(job):
    """The stepper step a running job belongs to, by its action; anything unknown shows under Model."""
    return JOB_STEP.get(str(job.get("action") or ""), 3)


def step_state(assets, jobs=()):
    """A creation's stepper state, derived from what it holds: its latest picture, latest mesh, rigged mesh,
    and the jobs touching it. No second store — this is the whole answer (pure, unit-tested in
    tests/stepper_test.py; the server hands it to the page via /api/groups/<root> and the card keys).

    Each step gets a state: done (✓ + summary), out (its result is kept but the newer picture/mesh outranks
    it), open (where the stepper starts), todo (greyed one-liner), na (skipped: a .GLB started at Model),
    working (its job is running — the job's id rides along)."""
    assets = sorted(assets, key=lambda a: (float(a.get("created") or 0), a.get("id") or ""))
    ids = {asset["id"] for asset in assets}
    images = [a for a in assets if a.get("kind") == "image"]
    meshes = [a for a in assets if a.get("kind") == "mesh"]
    # The current model is the newest mesh that is not a draft: "Make current" on an unrigged version (or removing
    # a rig) drafts the rigged one, and the stepper must then stand at Model, not at Animate.
    meshes = [a for a in meshes if not meta_of(a).get("draft")] or meshes
    rigged = [a for a in meshes if meta_of(a).get("rigged")]
    picture = images[-1] if images else None
    mesh = meshes[-1] if meshes else None
    rig = rigged[-1] if rigged else None

    busy = None
    for job in jobs:
        if job.get("status") not in ACTIVE_JOB_STATES:
            continue
        tied = (set(job.get("params", {}).get("inputs") or []) & ids) or (set(job.get("outputs") or []) & ids)
        if not tied:
            continue
        if busy is None or float(job.get("created") or 0) >= float(busy.get("created") or 0):
            busy = job
    humanoid = (mesh.get("params") or {}).get("humanoid") if mesh else None
    if not isinstance(humanoid, bool):
        humanoid = None

    out_of_date = set()
    if picture and mesh and float(picture.get("created") or 0) > float(mesh.get("created") or 0):
        out_of_date.update((3, 4, 5))   # the picture moved on; the model made from the old one is kept, not deleted
    if rig and mesh and float(mesh.get("created") or 0) > float(rig.get("created") or 0):
        out_of_date.update((4, 5))      # a newer model stands unrigged behind the rig

    done = {1: bool(assets), 2: bool(picture), 3: bool(mesh), 4: bool(rig), 5: bool(rig)}
    furthest = 5 if rig else 3 if mesh else 2 if picture else 1
    open_step = job_step(busy) if busy is not None else furthest

    start = assets[0] if assets else None
    summaries = {
        1: (".GLB uploaded" if start is not None and start.get("kind") == "mesh"
            else str((start.get("prompt") if start else "") or "a description").strip()[:48] or "a description"),
        2: picture_note(picture) if picture else "",
        3: (f"{picture_note(picture)} → {engine_note(mesh)}" if picture and mesh
            else engine_note(mesh) if mesh else ""),
        4: ("Rig from your points" if (rig.get("params") or {}).get("action") == "rig_markers"
            else "Automatic rig") if rig else "",
        5: (f"{len(meta_of(rig).get('clips') or [])} clips" if meta_of(rig).get("clips")
            else "Starter animations") if rig else "",
    }
    steps = []
    for index in range(1, 6):
        if busy is not None and job_step(busy) == index:
            state, job_id = "working", busy["id"]
        elif not done[index]:
            state, job_id = ("na" if index == 2 and mesh and not picture else "todo"), None
        elif index in out_of_date:
            state, job_id = "out", None
        else:
            state, job_id = "done", None
        steps.append({"i": index, "title": STEP_TITLES[index - 1], "state": state,
                      "summary": summaries[index], "job": job_id})

    return {
        "steps": steps,
        "busy": {"step": job_step(busy), "job": busy["id"]} if busy is not None else None,
        "open": open_step, "furthest": furthest,
        "badge": "Rigged character" if rig else "Static mesh" if mesh else "Picture" if picture else "New",
        "engine": engine_note(mesh) if mesh else "",
        "stopped": "Rigged & animated" if rig else "Model ready" if mesh else
                   "Picture ready" if picture else "Started",
        "humanoid": humanoid,
        "current": {"picture": picture["id"] if picture else None,
                    "mesh": mesh["id"] if mesh else None,
                    "rig": rig["id"] if rig else None},
    }
