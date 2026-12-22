#!/usr/bin/env python3
"""Settle one company on one entity_id, across every file that names it.

entity_id is an exact-match dimension in calc/resolution.py, so
jci_johnson_controls_india_private_limited and
jci_johnson_controls_india_pvt_ltd are two companies. Across nine real
sources, 45 rows were split between exactly those two spellings, under three
different forwarders.

The visible half of the damage is an invoice under one spelling not finding
rates filed under the other -- an escalation. The invisible half is worse: the
same lane under both spellings never registers as a conflict, because the rows
do not share a key, so two prices for one lane survive every check.

  list                      spellings that name one company, and typos
  apply --mapping <file>    settle each on one spelling, across all files

Two operations, one safety rule. Unifying picks one of the spellings already
in use. Correcting a typo (ltrd for ltd) introduces one that is not. Both are
allowed only when the target names the SAME company as the source, which is
tested rather than trusted.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
import rate_inventory as RI  # noqa: E402

DEFAULT_DIR = ROOT / "rate-drafts"


def canonical_core(entity_id: str) -> str:
    """The company an id names, with legal forms AND their misspellings gone.

    This is the whole safety rule. Two ids may be settled on one another only
    if this agrees, which holds for a spelling difference (pvt ltd / private
    limited) and for a corrected typo (ltrd -> ltd), and fails for two
    genuinely different companies -- the one mistake that must never be made,
    because merging them is not recoverable from the store afterwards.
    """
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(entity_id).lower()) if t]
    drop = set(RI.LEGAL_FORMS) | set(RI.suffix_typos(entity_id))
    return " ".join(t for t in tokens if t not in drop)


def survey(files) -> dict:
    """entity_id -> {rows, carriers, files}, plus the core each one names."""
    seen: dict[str, dict] = {}
    for path, doc in files.items():
        for row in doc["rows"]:
            if not isinstance(row, dict):
                continue
            eid = row.get("entity_id")
            if not eid:
                continue
            e = seen.setdefault(str(eid), {
                "rows": 0, "carriers": set(), "files": set(),
                "core": canonical_core(eid), "typos": RI.suffix_typos(eid)})
            e["rows"] += 1
            e["carriers"].add(str(row.get("carrier_id", "?")))
            e["files"].add(path.name)
    return seen


def groups(seen: dict) -> dict:
    """Cores named by more than one spelling, or by one that carries a typo."""
    by_core: dict[str, list] = collections.defaultdict(list)
    for eid, e in seen.items():
        by_core[e["core"]].append(eid)
    return {core: sorted(ids) for core, ids in by_core.items()
            if len(ids) > 1 or any(seen[i]["typos"] for i in ids)}


def validate_mapping(mapping: dict, seen: dict) -> list[str]:
    """Every settlement must keep the company it started with."""
    problems = []
    for source, target in mapping.items():
        src, tgt = str(source).strip(), str(target or "").strip()
        if not tgt:
            problems.append(f"{src}: no spelling chosen")
            continue
        if src not in seen:
            problems.append(f"{src}: no rows carry this entity_id -- "
                            "run `list` and settle only what it reports")
            continue
        if src == tgt:
            continue
        if canonical_core(src) != canonical_core(tgt):
            problems.append(
                f"{src} -> {tgt}: these name different companies "
                f"({canonical_core(src)!r} vs {canonical_core(tgt)!r}). "
                "Merging two companies cannot be undone from the store: "
                "their rows become indistinguishable.")
            continue
        if tgt not in seen and not seen[src]["typos"]:
            problems.append(
                f"{src} -> {tgt}: {tgt} is not a spelling any row uses, and "
                f"{src} carries no misspelling to correct. Settle on one of "
                "the spellings already in the store.")
    return problems


def cmd_list(files, args) -> int:
    seen = survey(files)
    found = groups(seen)
    if not found:
        print(f"{len(seen)} entity id(s), each naming one company — nothing to settle")
        return 0

    total = sum(seen[i]["rows"] for ids in found.values() for i in ids)
    print(f"{total} row(s) across {len(found)} company(ies) that need settling.\n")
    for core, ids in sorted(found.items()):
        print(f"{core!r}")
        for eid in sorted(ids, key=lambda i: -seen[i]["rows"]):
            e = seen[eid]
            flag = f"   TYPO: {', '.join(e['typos'])}" if e["typos"] else ""
            print(f"      {e['rows']:>5} rows   {eid}   "
                  f"[{', '.join(sorted(e['carriers']))}]{flag}")
        if len(ids) == 1:
            print("      One spelling, but it carries a misspelled legal form. "
                  "An invoice\n      will spell it correctly and match nothing.")
        print()

    if args.out:
        skeleton = {eid: "" for ids in found.values() for eid in ids}
        args.out.write_text(
            "# Give each entity_id the ONE spelling its company should keep.\n"
            "# Map the chosen spelling to itself too, so the file records the\n"
            "# decision rather than leaving it implied.\n"
            "#   jci_..._private_limited: jci_..._pvt_ltd      settle on the other\n"
            "#   jci_..._pvt_ltd:         jci_..._pvt_ltd      this one is kept\n"
            "# A target naming a different company is refused.\n\n"
            + yaml.dump(skeleton, allow_unicode=True, sort_keys=False, width=10_000),
            encoding="utf-8")
        print(f"skeleton written to {args.out}")
    return 1


def cmd_apply(files, args) -> int:
    raw = yaml.safe_load(args.mapping.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        print("error: the mapping must be a map of entity_id to entity_id",
              file=sys.stderr)
        return 2
    mapping = {str(k).strip(): str(v).strip()
               for k, v in raw.items() if str(v or "").strip()}
    if not mapping:
        print("nothing to apply -- every entry in the mapping is blank")
        return 0

    seen = survey(files)
    problems = validate_mapping(mapping, seen)
    if problems:
        print(f"REFUSED: {len(problems)} problem(s) in the mapping:",
              file=sys.stderr)
        for p in problems[:20]:
            print(f"  {p}", file=sys.stderr)
        return 2

    when = dt.datetime.now(dt.UTC).date().isoformat()
    moves: collections.Counter = collections.Counter()
    touched: set = set()
    for path, doc in files.items():
        for row in doc["rows"]:
            if not isinstance(row, dict):
                continue
            eid = str(row.get("entity_id") or "")
            target = mapping.get(eid)
            if not target or target == eid:
                continue
            row["entity_id"] = target
            prov = row.setdefault("provenance", {})
            if isinstance(prov, dict):
                prov.setdefault("entity_settlements", []).append(
                    {"was": eid, "now": target,
                     "settled_by": args.reviewer, "settled_on": when})
            moves[(eid, target)] += 1
            touched.add(path)

    if not moves:
        print("every row already carries its chosen spelling")
        return 0

    print(f"{sum(moves.values())} row(s) would move:")
    for (src, tgt), n in moves.most_common():
        print(f"  {n:>5}  {src}\n         -> {tgt}")
    print("\nRows that were invisible to each other will now share a key, so "
          "`rate_inventory.py\nconflicts` may report overlaps it could not see "
          "before. Those are real.")
    if not args.yes:
        print("\nnothing written -- add --yes to apply")
        return 0

    unwritable = [p for p in touched if not DS.writable(p)]
    if unwritable:
        print(f"REFUSED: cannot write back to {unwritable[0].name}; re-emit the "
              "extraction as .jsonl and work from that.", file=sys.stderr)
        return 2
    for path in sorted(touched):
        DS.write(path, files[path]["rows"])
    print(f"\nupdated {sum(moves.values())} rows in {len(touched)} file(s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="spellings that name one company")
    p.add_argument("--out", type=pathlib.Path,
                   help="write a mapping skeleton to this file")

    p = sub.add_parser("apply", help="settle each company on one spelling")
    p.add_argument("--mapping", type=pathlib.Path, required=True)
    p.add_argument("--reviewer", required=True, help="who approved these")
    p.add_argument("--yes", action="store_true")

    args = ap.parse_args()
    try:
        files = {path: {"rows": rows}
                 for path, rows in DS.discover(args.dir).items()}
    except DS.DraftStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return cmd_list(files, args) if args.cmd == "list" else cmd_apply(files, args)


if __name__ == "__main__":
    sys.exit(main())
