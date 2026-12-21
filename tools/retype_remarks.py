#!/usr/bin/env python3
"""Type the remarks already captured in draft rows, without re-reading the source.

When the condition taxonomy grows, rows extracted earlier keep `unparsed`
remarks that are now typeable -- and an unparsed remark leaves its rate
unenforceable. The obvious fix is to re-extract, but that re-reads the
spreadsheet for no gain: the remark text is already on the rows, verbatim.

It is also far smaller than it looks. On a real card 2,691 unparsed rows were
about 28 distinct strings, because remarks are boilerplate. So the work is
typing 28 strings, then applying the mapping to every row that carries each one.

  list                      distinct unparsed remarks, by how many rows carry them
  apply --mapping <file>    apply a {text -> conditions} mapping back to the rows

The mapping is written by a human or by the rate-librarian skill; this tool does
the mechanical part and refuses to guess at the judgement part.
"""
from __future__ import annotations

import argparse
import collections
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
sys.path.insert(0, str(ROOT / "calc"))

import conditions as C  # noqa: E402

DEFAULT_DIR = ROOT / "rate-drafts"


class RetypeError(Exception):
    pass


def load_files(directory: pathlib.Path) -> dict[pathlib.Path, dict]:
    """Draft rows by file. Reads yaml, json, jsonl and csv -- see draft_store."""
    try:
        return {path: {"rows": rows}
                for path, rows in DS.discover(directory).items()}
    except DS.DraftStoreError as exc:
        raise RetypeError(str(exc)) from exc


def unparsed_in(row: dict):
    for cond in row.get("conditions") or []:
        if isinstance(cond, dict) and cond.get("type") == "unparsed":
            yield cond


def distinct_unparsed(files) -> collections.Counter:
    counts = collections.Counter()
    for doc in files.values():
        for row in doc["rows"]:
            if not isinstance(row, dict):
                continue
            for cond in unparsed_in(row):
                text = (cond.get("source_text") or "").strip()
                if text:
                    counts[text] += 1
    return counts


def validate_mapping(mapping: dict) -> list[str]:
    """Every replacement must be a condition the evaluator understands.

    A mapping that invents a type would put a condition in the store that no
    audit can evaluate, which is worse than leaving the remark unparsed: at
    least `unparsed` is honest about being unread.
    """
    problems = []
    for text, conds in mapping.items():
        if not isinstance(conds, list) or not conds:
            problems.append(f"{text[:48]!r}: replacement must be a non-empty list")
            continue
        for cond in conds:
            if not isinstance(cond, dict) or "type" not in cond:
                problems.append(f"{text[:48]!r}: every condition needs a type")
                continue
            if cond["type"] not in C.CONDITION_TYPES:
                problems.append(
                    f"{text[:48]!r}: unknown condition type {cond['type']!r}. "
                    "Adding a type is a change to calc/conditions.py, its vectors "
                    "and the librarian reference together."
                )
            if not str(cond.get("source_text") or "").strip():
                problems.append(f"{text[:48]!r}: every condition keeps its source_text")
    return problems


def cmd_list(files, args) -> int:
    counts = distinct_unparsed(files)
    if not counts:
        print("no unparsed remarks — nothing to retype")
        return 0
    total = sum(counts.values())
    print(f"{total} rows carry an unparsed remark, in {len(counts)} distinct strings.")
    print("Typing the strings is the work; the rows follow.\n")
    for text, n in counts.most_common():
        print(f"{n:>6}  {text}")
    if args.out:
        skeleton = {text: [{"type": "unparsed", "source_text": text}]
                    for text, _ in counts.most_common()}
        args.out.write_text(
            "# Replace each `unparsed` entry with the conditions that remark means.\n"
            "# Leave one as `unparsed` if it genuinely cannot be typed -- that is a\n"
            "# real answer, and honest about being unread.\n"
            "# Types: " + ", ".join(sorted(C.CONDITION_TYPES)) + "\n\n"
            + yaml.dump(skeleton, allow_unicode=True, sort_keys=False, width=10_000),
            encoding="utf-8")
        print(f"\nskeleton written to {args.out}")
    return 0


def cmd_apply(files, args) -> int:
    mapping = yaml.safe_load(args.mapping.read_text(encoding="utf-8")) or {}
    if not isinstance(mapping, dict):
        print("error: the mapping must be a map of remark text to conditions",
              file=sys.stderr)
        return 2

    problems = validate_mapping(mapping)
    if problems:
        print(f"REFUSED: {len(problems)} problem(s) in the mapping:", file=sys.stderr)
        for p in problems[:20]:
            print(f"  {p}", file=sys.stderr)
        return 2

    normalised = {k.strip(): v for k, v in mapping.items()}
    changed_rows = 0
    changed_conditions = 0
    untouched = collections.Counter()

    for doc in files.values():
        for row in doc["rows"]:
            if not isinstance(row, dict):
                continue
            conds = row.get("conditions") or []
            new_conds, touched = [], False
            for cond in conds:
                text = (cond.get("source_text") or "").strip() \
                    if isinstance(cond, dict) else ""
                if (isinstance(cond, dict) and cond.get("type") == "unparsed"
                        and text in normalised):
                    replacement = normalised[text]
                    if len(replacement) == 1 and replacement[0]["type"] == "unparsed":
                        untouched[text] += 1
                        new_conds.append(cond)
                        continue
                    new_conds.extend(replacement)
                    changed_conditions += 1
                    touched = True
                else:
                    new_conds.append(cond)
            if touched:
                row["conditions"] = new_conds
                changed_rows += 1

    print(f"{changed_rows} rows would be updated, "
          f"{changed_conditions} remarks typed")
    if untouched:
        print(f"{sum(untouched.values())} rows left unparsed by choice "
              f"({len(untouched)} strings)")
    if not args.yes:
        print("\nnothing written — add --yes to apply")
        return 0

    unwritable = [p for p in files if not DS.writable(p)]
    if unwritable:
        print(f"REFUSED: cannot write back to {unwritable[0].name}; re-emit the "
              "extraction as .jsonl and work from that.", file=sys.stderr)
        return 2
    for path, doc in files.items():
        DS.write(path, doc["rows"])
    print(f"\nupdated {changed_rows} rows")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="distinct unparsed remarks, by row count")
    p.add_argument("--out", type=pathlib.Path,
                   help="write a mapping skeleton to this file")

    p = sub.add_parser("apply", help="apply a remark -> conditions mapping")
    p.add_argument("--mapping", type=pathlib.Path, required=True)
    p.add_argument("--yes", action="store_true")

    args = ap.parse_args()
    try:
        files = load_files(args.dir)
    except RetypeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return cmd_list(files, args) if args.cmd == "list" else cmd_apply(files, args)


if __name__ == "__main__":
    sys.exit(main())
