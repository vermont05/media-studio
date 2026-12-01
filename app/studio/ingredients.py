"""Ingredients: named library assets you pull into any prompt with @name (the way Google Flow does).

An ingredient is an asset whose ingredient_name is set (unique per box, case-insensitive, [a-z0-9-]{1,40})
plus an ingredient_type. resolve() turns the @mentions in a prompt into the plain names and collects the
asset ids, so jobs.create can record them as inputs (lineage) and hand them to modules.
"""
import json
import re

from . import db
from .errors import UserError

NAME = re.compile(r"[a-z0-9-]{1,40}")
MENTION = re.compile(r"@([A-Za-z0-9][A-Za-z0-9-]{0,40})")
TYPES = ("character", "setting", "prop", "style", "voice")


def check_name(name):
    """The name in its stored form (lowercase), or a clear UserError. Names are unique per box, so
    the caller checks that separately (it needs the asset id being patched)."""
    text = str(name).strip().lower()
    if not NAME.fullmatch(text):
        raise UserError("An ingredient name is 1-40 characters: lowercase a-z, digits and '-' (no spaces, no @).")
    return text


def check_unique(name, asset_id):
    """No two assets in this box share a name (case-insensitive), excluding the asset being patched."""
    row = db.conn().execute("SELECT id FROM assets WHERE lower(ingredient_name) = ? AND id != ? LIMIT 1",
                            (name, asset_id)).fetchone()
    if row is not None:
        raise UserError(f"The ingredient name '@{name}' is already used by asset {row['id']}.")


def check_type(value):
    """character / setting / prop / style / voice, or None to clear it."""
    if value is None or value == "":
        return None
    text = str(value).strip().lower()
    if text not in TYPES:
        raise UserError(f"Ingredient type is one of: {', '.join(TYPES)}.")
    return text


def list_ingredients(q=None, limit=200):
    """The picker's list: every named asset, newest first; q filters the names."""
    sql, args = "SELECT id, kind, ingredient_name, ingredient_type, meta FROM assets WHERE ingredient_name IS NOT NULL", []
    if q:
        sql += " AND ingredient_name LIKE ?"
        args.append(f"%{str(q).strip().lower()}%")
    sql += " ORDER BY created DESC LIMIT ?"
    args.append(max(1, int(limit)))
    items = []
    for row in db.conn().execute(sql, args):
        try:
            meta = json.loads(row["meta"]) if row["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        items.append({"name": row["ingredient_name"], "type": row["ingredient_type"] or "character",
                      "id": row["id"], "kind": row["kind"], "thumb": f"/files/{row['id']}",
                      "poster": bool(meta.get("poster"))})
    return items


def resolve(prompt):
    """(prompt with @name replaced by the plain name, mentioned asset ids, first mention first).
    An @word no ingredient answers to stays exactly as typed."""
    text = str(prompt or "")
    ids, seen = [], set()

    def replace(match):
        name = match.group(1).lower()
        row = db.conn().execute("SELECT id FROM assets WHERE lower(ingredient_name) = ? LIMIT 1",
                                (name,)).fetchone()
        if row is None:
            return match.group(0)
        if row["id"] not in seen:
            seen.add(row["id"])
            ids.append(row["id"])
        return name

    return MENTION.sub(replace, text), ids
