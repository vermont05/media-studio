#!/usr/bin/env python3
"""One tidy pass over a library that predates the creations view: group every asset by the lineage its
parents already record, and mark what is in between as a draft.

Dry run by default — it only prints: the creations it found, which files would become drafts, and why.
--apply writes meta.group / meta.draft / meta.drafted_at and nothing else (drafted_at is now, so the
auto-trash gives you draft_days days before any of it moves). It never moves a file and never deletes
anything. Run the dry run first, read it, then run it again with --apply.

Run from the repo root:  python3 tools/library_tidy.py [--apply] [--config box.toml]
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import config as config_mod   # noqa: E402
from studio import db, lineage            # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(ROOT / "box.toml"))
    parser.add_argument("--apply", action="store_true", help="write the flags (files are never moved)")
    args = parser.parse_args()

    cfg = config_mod.load(args.config)
    db.init(cfg["db_path"])
    report = lineage.tidy(apply_changes=args.apply)

    print(f"== {cfg['db_path']}")
    print(f"== {report['assets']} assets in {report['groups']} creation(s); "
          f"{report['lone']} of them are alone")
    print(f"== would draft {report['drafted']} file(s), stamp meta.group on {report['stamped']}")
    for line in report["lines"]:
        print(line)
    if args.apply:
        print(f"== applied: {report['written']} asset record(s) updated "
              f"([library] draft_days = {lineage.draft_days(cfg)} days before a draft is trashed)")
    else:
        print("== dry run: nothing was written. Run again with --apply to write these flags.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
