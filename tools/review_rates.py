#!/usr/bin/env python3
"""Review extracted rate rows: the maker-checker gate, as a local tool.

The librarian never approves its own extraction, which leaves every row in
`draft` and nothing able to move it. In production that gate is Dataverse. This
is the same gate for the experiment, so rates can actually reach a usable state.

The organising idea: reviewing 7,708 rows is not 7,708 decisions. It is a few
dozen decisions that each unblock hundreds of rows -- what divisor does AIR
use, which port is "SHA", is this zero free or out of scope. So `decisions`
lists them by how many rows each one releases, and that is where a reviewer
should start.

  python tools/review_rates.py status
  python tools/review_rates.py decisions
  python tools/review_rates.py approve --reviewer <name> --clean --yes
  python tools/review_rates.py reject  --reviewer <name> --flag negative_figure \
      --reason "credit column, not a rate" --yes
"""
from __future__ import annotations

import argparse
import collections
import datetime
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
sys.path.insert(0, str(ROOT / "calc"))

import defaults as D  # noqa: E402
DEFAULT_DIR = ROOT / "rate-drafts"

# Flags that make a row unusable for auditing. A row carrying one cannot be
# approved without an explicit override naming the flag, because approving it
# would put a figure nobody can compute with in front of a payment decision.
BLOCKING_FLAGS = {
    "lane_unmapped": "no lane key, so no invoice can resolve to this row",
    "no_basis": "a surcharge with no basis cannot be computed at all",
    "missing_divisor": "chargeable weight cannot be derived",
    "missing_increment": "chargeable weight cannot be rounded",
    "missing_aggregation": "multi-piece weight is ambiguous by up to 10%",
    "missing_wm_parameters": "W/M basis cannot be computed",
    "figure_unreadable": "the number itself is not known",
    "negative_figure": "the calculation layer refuses to compute with it",
    "currency_ambiguous": "the amount's currency is not established",
    "zero_ambiguous": "free and out-of-scope lead to opposite verdicts",
    "region_lane": "a region is not a lane key resolution can match",
    "open_ended_validity": "no end date, so the row never lapses and never escalates",
    "overlap_suspected": "two rows would make an invoice unresolvable",
    "example_mismatch": "the document contradicts itself or was misread",
}

# Advisory: worth a look, but they do not stop an audit.
ADVISORY_FLAGS = {"ladder_anomaly", "unparsed_remark"}

# Flags that stop blocking once an industry default covers the parameter for
# that service. Rank 3 of the precedence ladder: a contract wins, then the
# carrier's notice, then these. The row still records that the value came from
# a default, so the report can say so.
DEFAULTABLE = {
    "missing_divisor": "divisor",
    "missing_increment": "increment_kg",
    "missing_aggregation": "aggregation",
    "missing_wm_parameters": "wm_tonne_per_cbm",
}

TERMINAL = {"approved", "rejected", "superseded", "expired"}


class ReviewError(Exception):
    pass


def load_files(directory: pathlib.Path) -> dict[pathlib.Path, dict]:
    """Draft rows by file. Reads yaml, json, jsonl and csv -- see draft_store."""
    try:
        return {path: {"rows": rows}
                for path, rows in DS.discover(directory).items()}
    except DS.DraftStoreError as exc:
        raise ReviewError(str(exc)) from exc


def rate_rows(files: dict[pathlib.Path, dict]):
    """(path, index, row) for every rate row, in a stable order."""
    for path in sorted(files):
        for i, row in enumerate(files[path]["rows"]):
            if isinstance(row, dict) and row.get("row_type", "rate") == "rate":
                yield path, i, row


def flags_of(row: dict) -> list[str]:
    raw = row.get("flags") or []
    if isinstance(raw, str):
        raw = [raw]
    return [str(f) for f in raw]


def blocking_of(row: dict, config: dict | None = None) -> list[str]:
    """Blocking flags, minus any an industry default already answers."""
    service = row.get("service") or ""
    out = []
    for f in flags_of(row):
        if f not in BLOCKING_FLAGS:
            continue
        parameter = DEFAULTABLE.get(f)
        if parameter and not D.blocks_approval(service, parameter,
                                               row.get(parameter), config):
            continue
        out.append(f)
    return sorted(out)


def misflagged(row: dict, config: dict | None = None) -> list[str]:
    """Flags asking for a parameter this service does not have.

    Sea LCL has no volumetric divisor and FCL bills per container, so a
    missing_divisor flag there came from applying an air concept where it does
    not belong. Blocking on it would hold the rows forever on a question with
    no answer, and silently ignoring it would hide a fault in the extraction.
    """
    service = row.get("service") or ""
    return sorted(f for f in flags_of(row)
                  if (p := DEFAULTABLE.get(f)) and D.not_applicable(service, p, config))


def save(files: dict[pathlib.Path, dict]) -> None:
    unwritable = [p for p in files if not DS.writable(p)]
    if unwritable:
        raise ReviewError(
            f"cannot write back to {unwritable[0].name}: a flat CSV row cannot "
            "carry the nested conditions and provenance these rows hold. "
            "Re-emit the extraction as .jsonl and work from that."
        )
    for path, doc in files.items():
        DS.write(path, doc["rows"])


# --- commands -----------------------------------------------------------------

def duplicate_ids(files) -> dict:
    """Rate ids appearing in more than one file.

    An extraction commonly emits the same rows as both CSV and JSONL. Both are
    readable, so without this the tools count every row twice and a reviewer
    approves the same rate in two places.
    """
    seen: dict[str, set] = collections.defaultdict(set)
    for path, _, row in rate_rows(files):
        rid = row.get("rate_card_id")
        if rid:
            seen[str(rid)].add(path.name)
    return {rid: sorted(names) for rid, names in seen.items() if len(names) > 1}


def cmd_status(files) -> int:
    dupes = duplicate_ids(files)
    if dupes:
        names = sorted({n for names in dupes.values() for n in names})
        print(f"WARNING: {len(dupes)} rate ids appear in more than one file "
              f"({', '.join(names)}).")
        print("An extraction often emits the same rows as both CSV and JSONL. "
              "Keep one and move the other out of this directory, or every row "
              "is counted and reviewed twice.\n")

    by_status = collections.Counter()
    blocked = 0
    for _, _, row in rate_rows(files):
        by_status[row.get("status", "draft")] += 1
        if row.get("status") not in TERMINAL and blocking_of(row):
            blocked += 1

    total = sum(by_status.values())
    print(f"{total} rate rows across {len(files)} file(s)\n")
    for status, n in sorted(by_status.items(), key=lambda kv: -kv[1]):
        print(f"  {status:<12} {n:>6}")
    pending = total - sum(by_status[s] for s in TERMINAL)
    print(f"\n  {pending} awaiting review, of which {blocked} carry a blocking flag")
    if pending:
        print("\nStart with: python tools/review_rates.py decisions")
    return 0


def covered_by_default(files) -> collections.Counter:
    """Flags that would block but for a default, so the reviewer sees them."""
    out = collections.Counter()
    for _, _, row in rate_rows(files):
        if row.get("status") in TERMINAL:
            continue
        service = row.get("service") or ""
        for f in flags_of(row):
            parameter = DEFAULTABLE.get(f)
            if not parameter:
                continue
            r = D.resolve_parameter(service, parameter, row.get(parameter))
            # Only genuine defaults belong here. A not_applicable parameter is a
            # mis-flag, reported separately, and has no value to show.
            if r["source"] == "default":
                out[(service, parameter, r["value"], r["confidence"])] += 1
    return out


# Flags whose subject really is the remark text; for everything else the row's
# identity is far more useful than whatever source_text happened to hold.
TEXT_FLAGS = {"unparsed_remark", "zero_ambiguous", "currency_ambiguous",
              "figure_unreadable"}


def sample_for(flag: str, row: dict) -> str:
    """One line a reviewer can act on.

    Printing provenance.source_text for every flag was close to useless: on a
    missing_divisor row it showed port codes, which say nothing about the
    missing divisor. What a reviewer needs is which row, and for the flags whose
    subject is text, the text.
    """
    rid = row.get("rate_card_id") or "?"
    lane = row.get("lane_key") or "(lane unmapped)"
    period = f"{row.get('effective_from','?')}..{row.get('effective_to','?')}"
    identity = f"{rid}  {lane}  {period}"

    if flag in TEXT_FLAGS:
        text = (row.get("provenance") or {}).get("source_text") or ""
        for cond in row.get("conditions") or []:
            if isinstance(cond, dict) and cond.get("source_text"):
                text = cond["source_text"]
                break
        if text:
            return f"{identity}\n                   text: {str(text)[:76]}"
    return identity


def cmd_decisions(files) -> int:
    """Pending decisions, ordered by how many rows each one releases."""
    groups: dict[tuple, list] = collections.defaultdict(list)
    clean = 0
    for path, i, row in rate_rows(files):
        if row.get("status") in TERMINAL:
            continue
        blockers = blocking_of(row)
        if not blockers:
            clean += 1
            continue
        for flag in blockers:
            groups[(flag, row.get("service") or "-", row.get("carrier_id") or "-")].append(row)

    if not groups and not clean:
        print("nothing awaiting review")
        return 0

    print("Pending decisions, most rows released first.\n")
    ordered = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    for (flag, service, carrier), rows in ordered:
        print(f"  {len(rows):>5} rows   {flag}")
        print(f"              {carrier} / {service} — {BLOCKING_FLAGS[flag]}")
        print(f"              e.g. {sample_for(flag, rows[0])}")
        print()

    if clean:
        print(f"  {clean:>5} rows   carry no blocking flag and can be approved as a batch")
        print("              python tools/review_rates.py approve --reviewer <you> "
              "--clean --yes\n")

    mis = collections.Counter()
    for _, _, row in rate_rows(files):
        if row.get("status") in TERMINAL:
            continue
        for f in misflagged(row):
            mis[(row.get("service") or "-", f)] += 1
    if mis:
        print("Mis-flagged by the extraction — the parameter does not apply to "
              "this service:")
        for (service, flag), n in mis.most_common():
            print(f"  {n:>5} rows   {service} {flag}")
        print("  Not a decision for you. These do not block approval; the flag "
              "itself\n  is the fault, and worth fixing in the extraction.\n")

    defaulted = covered_by_default(files)
    if defaulted:
        print("Filled from industry convention, not stated in the contract:")
        for (service, parameter, value, confidence), n in defaulted.most_common():
            mark = "" if confidence == "high" else f"  [{confidence} confidence]"
            print(f"  {n:>5} rows   {service} {parameter} = {value}{mark}")
        print("  These no longer block approval. The audit report shows them as")
        print("  defaults, so a dispute never rests on an unstated assumption.")
        print("  Edit config/contract-defaults.yaml to change them.\n")

    advisory = collections.Counter()
    for _, _, row in rate_rows(files):
        if row.get("status") in TERMINAL:
            continue
        for f in flags_of(row):
            if f in ADVISORY_FLAGS:
                advisory[f] += 1
    if advisory:
        print("Advisory only, not blocking:")
        for f, n in advisory.most_common():
            print(f"  {n:>5} rows   {f}")
    return 0


def _select(files, args):
    """Rows this command applies to, with the reason any are skipped."""
    picked, skipped = [], []
    for path, i, row in rate_rows(files):
        if row.get("status") in TERMINAL:
            continue
        if args.file and args.file not in str(path):
            continue
        if args.service and row.get("service") != args.service:
            continue
        if args.carrier and row.get("carrier_id") != args.carrier:
            continue
        if args.flag and args.flag not in flags_of(row):
            continue
        blockers = blocking_of(row)
        if getattr(args, "clean", False) and blockers:
            continue
        picked.append((path, i, row, blockers))
    return picked, skipped


def cmd_approve(files, args) -> int:
    picked, _ = _select(files, args)
    if not picked:
        print("no rows match those filters")
        return 0

    # Maker-checker, enforced rather than documented.
    same_person = [(p, i, r) for p, i, r, _ in picked
                   if (r.get("submitted_by") or "").strip().casefold()
                   == args.reviewer.strip().casefold()]
    if same_person:
        print(f"REFUSED: {len(same_person)} of these rows were submitted by "
              f"{args.reviewer!r}.", file=sys.stderr)
        print("The whole control is that two different people look at the figure. "
              "Have someone else review them.", file=sys.stderr)
        return 2

    flagged = [(p, i, r, b) for p, i, r, b in picked if b]
    if flagged and not args.override_flag:
        print(f"REFUSED: {len(flagged)} rows carry a blocking flag.", file=sys.stderr)
        seen = collections.Counter(f for _, _, _, b in flagged for f in b)
        for f, n in seen.most_common():
            print(f"  {n:>5}  {f} — {BLOCKING_FLAGS[f]}", file=sys.stderr)
        print("\nResolve them, approve only --clean rows, or override one named flag "
              "with --override-flag <flag> --reason <why>.", file=sys.stderr)
        return 2
    if args.override_flag:
        if not args.reason:
            print("REFUSED: --override-flag needs --reason.", file=sys.stderr)
            return 2
        other = {f for _, _, _, b in flagged for f in b} - {args.override_flag}
        if other:
            print(f"REFUSED: rows also carry {', '.join(sorted(other))}. "
                  "An override names one flag.", file=sys.stderr)
            return 2

    print(f"{len(picked)} rows would be approved by {args.reviewer}")
    if args.override_flag:
        print(f"  overriding {args.override_flag}: {args.reason}")
    for path, _, _, _ in picked[:1]:
        print(f"  e.g. {path.name}")
    if not args.yes:
        print("\nnothing written — add --yes to apply")
        return 0

    today = datetime.date.today().isoformat()
    for path, i, row, _ in picked:
        row["status"] = "approved"
        row["reviewed_by"] = args.reviewer
        row["reviewed_on"] = today
        if args.reason:
            row["review_note"] = args.reason
    save(files)
    print(f"\napproved {len(picked)} rows")
    return 0


def cmd_reject(files, args) -> int:
    if not args.reason:
        print("REFUSED: a rejection needs --reason; it goes back to extraction.",
              file=sys.stderr)
        return 2
    picked, _ = _select(files, args)
    if not picked:
        print("no rows match those filters")
        return 0
    print(f"{len(picked)} rows would be rejected by {args.reviewer}: {args.reason}")
    if not args.yes:
        print("\nnothing written — add --yes to apply")
        return 0
    today = datetime.date.today().isoformat()
    for _, _, row, _ in picked:
        row["status"] = "rejected"
        row["reviewed_by"] = args.reviewer
        row["reviewed_on"] = today
        row["review_note"] = args.reason
    save(files)
    print(f"\nrejected {len(picked)} rows")
    return 0


def cmd_supersede(files, args) -> int:
    """Retire rows a re-extraction has replaced.

    Superseded rather than deleted: resolution reads by shipment date, so a
    verdict reached last month must still be traceable to the rows it was made
    against. Deleting them makes past audits unexplainable.
    """
    if not args.reason:
        print("REFUSED: superseding needs --reason.", file=sys.stderr)
        return 2
    picked = []
    for path, i, row in rate_rows(files):
        if row.get("status") == "superseded":
            continue
        if args.file and args.file not in str(path):
            continue
        if args.carrier and row.get("carrier_id") != args.carrier:
            continue
        picked.append(row)
    if not picked:
        print("no rows match those filters")
        return 0
    print(f"{len(picked)} rows would be superseded by {args.reviewer}: {args.reason}")
    if not args.yes:
        print("\nnothing written — add --yes to apply")
        return 0
    today = datetime.date.today().isoformat()
    for row in picked:
        row["status"] = "superseded"
        row["reviewed_by"] = args.reviewer
        row["reviewed_on"] = today
        row["review_note"] = args.reason
    save(files)
    print(f"\nsuperseded {len(picked)} rows")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="how many rows are in each state")
    sub.add_parser("decisions", help="pending decisions, by rows released")

    for name, help_text in (("approve", "approve rows"), ("reject", "reject rows")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--reviewer", required=True,
                       help="who is reviewing; must differ from submitted_by")
        p.add_argument("--file", help="substring of the draft file path")
        p.add_argument("--service")
        p.add_argument("--carrier")
        p.add_argument("--flag", help="only rows carrying this flag")
        p.add_argument("--reason")
        p.add_argument("--yes", action="store_true", help="actually write")
        if name == "approve":
            p.add_argument("--clean", action="store_true",
                           help="only rows with no blocking flag")
            p.add_argument("--override-flag",
                           help="approve despite this one flag; needs --reason")

    p = sub.add_parser("supersede", help="retire rows a re-extraction replaced")
    p.add_argument("--reviewer", required=True)
    p.add_argument("--file", help="substring of the draft file path")
    p.add_argument("--carrier")
    p.add_argument("--reason", required=True)
    p.add_argument("--yes", action="store_true")

    args = ap.parse_args()
    try:
        files = load_files(args.dir)
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        return _dispatch(args, files)
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _dispatch(args, files) -> int:
    if args.cmd == "status":
        return cmd_status(files)
    if args.cmd == "decisions":
        return cmd_decisions(files)
    if args.cmd == "approve":
        return cmd_approve(files, args)
    if args.cmd == "reject":
        return cmd_reject(files, args)
    if args.cmd == "supersede":
        return cmd_supersede(files, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
