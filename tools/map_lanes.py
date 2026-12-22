#!/usr/bin/env python3
"""Map loose port codes onto real UN/LOCODEs, and rebuild the lane keys.

A forwarder writes NSA, SHA, SIN where the store needs INNSA, CNSHA, SGSIN:
the three-character location with the two-letter country dropped. The row then
has no lane_key, no invoice can resolve to it, and -- because an empty key
collides with every other empty key -- it also poisons the overlap check.

It is far smaller than the row count suggests. Across nine real sources, 18
unmapped rows were five distinct codes, because a code repeats down a whole
card. So the work is five decisions, and the rows follow.

  list                      distinct loose codes, with the lanes they appear in
  apply --mapping <file>    apply a {code -> UN/LOCODE} mapping and rebuild keys

The country is deliberately NOT inferred. It is legible in the lane ids that
`list` prints beside each code, so a human reads it off and approves the
expansion once; parsing it out of a composite id would be guessing with a
string whose format varies, and a wrong guess files a rate under the wrong
port silently.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
import rate_inventory as RI  # noqa: E402
sys.path.insert(0, str(ROOT / "calc"))

import lanes as L  # noqa: E402

DEFAULT_DIR = ROOT / "rate-drafts"

ORIGIN_TOKENS = {"origin", "pol", "loading", "from", "pickup"}
DEST_TOKENS = {"destination", "dest", "pod", "discharge", "delivery", "to"}


class MapLanesError(Exception):
    pass


def _tokens(name: str) -> set:
    import re
    return set(t for t in re.split(r"[^a-z0-9]+", name.lower()) if t)


def end_of(field: str) -> str | None:
    """Which end of the lane a place field names."""
    t = _tokens(field)
    if t & ORIGIN_TOKENS:
        return "origin"
    if t & DEST_TOKENS:
        return "destination"
    return None


def lane_type_of(row: dict) -> str | None:
    return RI.SERVICE_LANE_TYPE.get(str(row.get("service", "")).upper())


def is_loose(value: str, row: dict) -> bool:
    """A real code in the wrong shape for this row's service."""
    return RI.classify_place(value, row.get("service", ""))[0] == "LOOSE CODE"


def loose_codes(files) -> dict:
    """Distinct loose codes, with everything a reviewer needs to decide."""
    found: dict[str, dict] = {}
    for path, doc in files.items():
        for row in doc["rows"]:
            if not isinstance(row, dict) or (row.get("lane_key") or ""):
                continue
            for field in RI.place_fields([row]):
                value = row.get(field)
                if not isinstance(value, str) or not is_loose(value, row):
                    continue
                entry = found.setdefault(value, {
                    "rows": 0, "fields": set(), "ends": set(),
                    "services": set(), "lanes": set(), "files": set()})
                entry["rows"] += 1
                entry["fields"].add(field)
                entry["ends"].add(end_of(field) or "?")
                entry["services"].add(str(row.get("service", "?")))
                entry["files"].add(path.name)
                label = RI.row_label(row)
                if label != "?":
                    entry["lanes"].add(label)
    return found


def validate_mapping(mapping: dict, observed: dict) -> list[str]:
    """Refuse anything that is not a pure country-prefix expansion.

    Two refusals matter, and both protect against a silent mis-filing:

    A target whose tail is not the source code is not an expansion -- it
    re-points the rate at a DIFFERENT place. NSA -> INNSA adds the country;
    NSA -> CNSHA moves the cargo to Shanghai. Nothing in the output would say
    so afterwards, so it is refused here rather than reviewed later.

    A source that is a city, not a code, is the trap in docs/rate-intake.md
    section 7c item 2: folding Wuxi into the port it sails from discards the
    origin that prices the pre-carriage. That is a model decision, not a
    spelling fix, and this tool is not where it gets made.
    """
    problems = []
    for source, target in mapping.items():
        src, tgt = str(source).strip().upper(), str(target or "").strip().upper()
        if not tgt:
            problems.append(f"{src}: no expansion given")
            continue
        if src not in observed:
            problems.append(f"{src}: not a loose code in these rows -- "
                            f"run `list` and map only what it reports")
            continue
        if not L.RE_UNLOCODE.match(tgt) and not L.RE_IATA.match(tgt):
            problems.append(f"{src} -> {tgt}: not a UN/LOCODE or IATA code")
            continue
        if not tgt.endswith(src):
            problems.append(
                f"{src} -> {tgt}: not an expansion of {src}. Adding a country "
                f"prefix keeps the code ({src} -> XX{src}); this points the "
                f"rate at a different place, which no later check would catch.")
    return problems


def apply_to_row(row: dict, mapping: dict, reviewer: str, when: str) -> bool:
    """Substitute the codes on one row. Returns whether anything changed."""
    changed = False
    for field in RI.place_fields([row]):
        value = row.get(field)
        if not isinstance(value, str):
            continue
        target = mapping.get(value.strip().upper())
        if not target or not is_loose(value, row):
            continue
        row[field] = target
        prov = row.setdefault("provenance", {})
        if isinstance(prov, dict):
            prov.setdefault("lane_mappings", []).append(
                {"field": field, "was": value, "now": target,
                 "mapped_by": reviewer, "mapped_on": when})
        changed = True
    return changed


def ends_of(row: dict) -> tuple[str | None, str | None]:
    """The row's origin and destination codes, if it names them at all."""
    origin = destination = None
    for field in RI.place_fields([row]):
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            continue
        end = end_of(field)
        if end == "origin" and origin is None:
            origin = value.strip()
        elif end == "destination" and destination is None:
            destination = value.strip()
    return origin, destination


def rebuild_key(row: dict) -> tuple[str | None, str]:
    """The row's lane_key once its codes are right, or why it still has none."""
    lane_type = lane_type_of(row)
    if not lane_type:
        return None, f"no lane type for service {row.get('service')!r}"
    origin, destination = ends_of(row)
    missing = [n for n, v in (("origin", origin), ("destination", destination))
               if not v]
    if missing:
        return None, (f"no {' or '.join(missing)} code on the row. These lanes "
                      "are quoted door-to-door, so there is no port to map -- "
                      "see docs/rate-intake.md section 7c item 2")
    try:
        return L.normalize_lane(lane_type, origin, destination,
                                row.get("carrier_id")), ""
    except L.LaneError as exc:
        return None, str(exc)


def clear_flag(row: dict) -> None:
    """Drop lane_unmapped once the row has a key.

    It is a blocking flag, so leaving it kept a correctly mapped row
    unapprovable. Every other flag stays: this answers only the lane.
    """
    flags = row.get("flags")
    if isinstance(flags, list) and "lane_unmapped" in flags:
        row["flags"] = [f for f in flags if f != "lane_unmapped"]


def cmd_list(files, args) -> int:
    found = loose_codes(files)
    if not found:
        print("no loose codes among the unmapped rows")
        return 0

    total = sum(e["rows"] for e in found.values())
    print(f"{total} unmapped row(s) carry {len(found)} distinct loose code(s).")
    print("Read the country off the lanes beside each code, then map it once.\n")
    for code, e in sorted(found.items(), key=lambda kv: -kv[1]["rows"]):
        print(f"{code}   {e['rows']} rows   "
              f"{'/'.join(sorted(e['ends']))}   "
              f"{', '.join(sorted(e['services']))}   "
              f"[{', '.join(sorted(e['files']))}]")
        for lane in sorted(e["lanes"])[:4]:
            print(f"        {lane}")
        if len(e["lanes"]) > 4:
            print(f"        ... and {len(e['lanes']) - 4} more lane(s)")
        print()

    if args.out:
        skeleton = {code: "" for code in
                    sorted(found, key=lambda c: -found[c]["rows"])}
        args.out.write_text(
            "# Give each code its full UN/LOCODE (sea) or IATA code (air).\n"
            "# The expansion must KEEP the code and add the country in front:\n"
            "#   NSA: INNSA     ok -- same place, country added\n"
            "#   NSA: CNSHA     REFUSED -- that is a different place\n"
            "# Leave one blank to skip it.\n\n"
            + yaml.dump(skeleton, allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        print(f"skeleton written to {args.out}")
    return 0


def cmd_apply(files, args) -> int:
    raw = yaml.safe_load(args.mapping.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        print("error: the mapping must be a map of code to UN/LOCODE",
              file=sys.stderr)
        return 2
    mapping = {str(k).strip().upper(): str(v).strip().upper()
               for k, v in raw.items() if str(v or "").strip()}
    if not mapping:
        print("nothing to apply -- every entry in the mapping is blank")
        return 0

    problems = validate_mapping(mapping, loose_codes(files))
    if problems:
        print(f"REFUSED: {len(problems)} problem(s) in the mapping:",
              file=sys.stderr)
        for p in problems[:20]:
            print(f"  {p}", file=sys.stderr)
        return 2

    when = dt.datetime.now(dt.UTC).date().isoformat()
    changed_rows = keyed = 0
    touched: set = set()
    still_unmapped: collections.Counter = collections.Counter()

    for path, doc in files.items():
        for row in doc["rows"]:
            if not isinstance(row, dict) or (row.get("lane_key") or ""):
                continue
            if apply_to_row(row, mapping, args.reviewer, when):
                changed_rows += 1
                touched.add(path)
            key, why = rebuild_key(row)
            if key:
                row["lane_key"] = key
                clear_flag(row)
                touched.add(path)
                keyed += 1
            else:
                still_unmapped[why] += 1

    print(f"{changed_rows} row(s) had a code rewritten; "
          f"{keyed} now have a lane_key.")
    if still_unmapped:
        print(f"\n{sum(still_unmapped.values())} row(s) still have none:")
        for why, n in still_unmapped.most_common():
            print(f"  {n:>5}  {why}")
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
    print(f"\nupdated {changed_rows} rows in {len(touched)} file(s)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="distinct loose codes and their lanes")
    p.add_argument("--out", type=pathlib.Path,
                   help="write a mapping skeleton to this file")

    p = sub.add_parser("apply", help="apply a code -> UN/LOCODE mapping")
    p.add_argument("--mapping", type=pathlib.Path, required=True)
    p.add_argument("--reviewer", required=True,
                   help="who approved these expansions")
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
