#!/usr/bin/env python3
"""Answer "do we already have this rate?" over locally extracted draft rows.

During the experiment there is no rate store yet -- the real one is Dataverse
inside the tenant -- so nothing remembers what has been extracted. This reads
the draft files the Rate Librarian writes and answers the three questions that
actually come up:

  seen      Has this document been extracted before?        (by content hash)
  covers    Is this lane covered on this date?              (same rule as resolution)
  conflicts Which rows overlap and would make an invoice unresolvable?

"Covered" delegates to calc/resolution.py so there is one definition of it, and
the one the production flow will implement.

Usage:
  python tools/rate_inventory.py list
  python tools/rate_inventory.py seen <file>
  python tools/rate_inventory.py covers --carrier dhl_express --entity acme_hk \
      --service EXPRESS --lane DHL_EXPRESS:CN5-DE5 --date 2026-11-05
  python tools/rate_inventory.py conflicts

Draft files are read from rate-drafts/ by default; see --dir. That directory is
gitignored: extracted rates are commercial data and do not belong in git.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
sys.path.insert(0, str(ROOT / "calc"))

import resolution as R  # noqa: E402
import ruleset as RS  # noqa: E402

DEFAULT_DIR = ROOT / "rate-drafts"


def display_path(path: pathlib.Path) -> str:
    """Repo-relative where possible, absolute otherwise.

    Real rate files belong outside this repository, so --dir pointing somewhere
    else is the expected case, not an edge one.
    """
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def load_rows(directory: pathlib.Path) -> list[dict]:
    """Every rate row across every draft file. Reads yaml, json, jsonl and csv."""
    try:
        found = DS.discover(directory)
    except DS.DraftStoreError:
        return []
    rows = []
    for path, items in found.items():
        for item in items:
            if item.get("row_type", "rate") == "rate":
                item.setdefault("_file", display_path(path))
                rows.append(item)
    return rows


def to_rate_row(item: dict) -> R.RateRow:
    """A draft row in the librarian's format, as resolution sees it."""
    return R.RateRow(
        rate_card_id=str(item.get("rate_card_id") or item.get("_file", "?")),
        carrier_id=item.get("carrier_id", ""),
        entity_id=item.get("entity_id", ""),
        service=item.get("service", ""),
        lane_key=item.get("lane_key") or "",
        currency=item.get("currency") or item.get("currency_code", ""),
        effective_from=str(item.get("effective_from", "")),
        effective_to=str(item.get("effective_to", "")),
        precedence=int(item.get("precedence", 20)),
        status=item.get("status", "draft"),
        domain=item.get("domain", "logistics"),
        quote_ref=item.get("quote_ref"),
    )


def file_hash(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seen_hashes(rows: list[dict]) -> dict[str, list[str]]:
    """Recorded source document hashes -> the files that recorded them."""
    out: dict[str, list[str]] = collections.defaultdict(list)
    for r in rows:
        h = (r.get("provenance") or {}).get("source_document_hash")
        if h:
            out[str(h)].append(r.get("_file", "?"))
    return out


def overlaps(a: R.RateRow, b: R.RateRow) -> bool:
    return a.effective_from <= b.effective_to and b.effective_from <= a.effective_to


# Fields that distinguish one priced thing from another on the same lane. A
# card commonly flattens these into separate rows -- 20GP, 40GP and 40HC for one
# port pair -- and two rows differing in one of them are not in conflict at all.
# Leaving them out of the key reported every such lane as an overlap.
CHARGE_DIMENSIONS = (
    "container_type", "equipment", "min_kg", "weight_break", "break_min_kg",
    "charge_type", "charge", "service_level", "product", "movement_type",
    "commodity",
)

# Never part of the key: they are the thing being compared, or per-row noise.
NEVER_KEY = {"effective_from", "effective_to", "rate_card_id", "provenance",
             "_file", "status", "flags", "conditions", "review_note",
             "reviewed_by", "reviewed_on", "submitted_by", "extracted_at"}

# The prices themselves. Two rows differing here is the definition of a
# conflict, not something that could tell them apart -- keying on a price would
# mean no two rates ever conflict, which is exactly the check being made.
PRICE_FIELDS = {"charges", "container_rates", "breaks", "surcharges",
                "surcharge_observations", "minimum_charge", "rate", "rate_raw",
                "rate_per_kg", "per_kg", "per_wm", "amount", "value", "minimum"}

# How much was shipped on this lane -- the tender's volume basis, carried
# through from the RFQ. It records history, it does not price anything, so it
# can never be a resolution dimension.
VOLUME_STATISTICS = {"gross_weight_kg", "volume_cbm", "shipment_reference_weight_kg",
                     "chargeable_weight_kg", "shipments", "shipment_count",
                     "annual_volume", "teu", "containers", "pieces"}

NOT_A_DIMENSION = NEVER_KEY | PRICE_FIELDS | VOLUME_STATISTICS


def present_dimensions(rows: list[dict]) -> list[str]:
    """Charge dimensions these rows actually carry."""
    return [d for d in CHARGE_DIMENSIONS
            if any(r.get(d) not in (None, "") for r in rows)]


def conflict_key(item: dict, dimensions: list[str]) -> tuple:
    row = to_rate_row(item)
    base = (row.domain, row.carrier_id, row.entity_id, row.service,
            row.lane_key, row.currency, row.precedence)
    return base + tuple(str(item.get(d) or "") for d in dimensions)


def find_conflicts(rows: list[dict]) -> list[tuple[dict, dict]]:
    """Rows sharing a key with overlapping validity.

    This is what makes an invoice unresolvable later: resolution refuses to
    tie-break, so two overlapping rows become an escalation rather than a
    verdict. Catching it at extraction time is far cheaper.

    The key includes whichever charge dimensions the rows carry, because two
    rows differing in container type or weight break price different things and
    are not in conflict.

    Rows whose lane never mapped are excluded. Their lane_key is the empty
    string, so keying on it makes every unmapped row the same lane as every
    other -- Bristol-UK and Dublin-IE collide, and one unmapped port code
    manufactures overlaps across a whole card. They are not known to be in
    conflict; they are not known to be anything until the lane is mapped.
    """
    live = [r for r in rows if r.get("status") in ("approved", "draft", "in_review")
            and (r.get("lane_key") or "")]
    dimensions = present_dimensions(live)

    groups: dict[tuple, list[dict]] = collections.defaultdict(list)
    for item in live:
        groups[conflict_key(item, dimensions)].append(item)

    out = []
    for members in groups.values():
        for i, a in enumerate(members):
            for b in members[i + 1:]:
                if overlaps(to_rate_row(a), to_rate_row(b)):
                    out.append((a, b))
    return out


def row_label(row: dict) -> str:
    """Something a reviewer can find the row by.

    Not every extraction writes rate_card_id, and a column of bare "?" tells a
    reviewer nothing about which rows to go and look at.
    """
    for field in ("rate_card_id", "unique_lane_id", "lane_key", "_file"):
        value = row.get(field)
        if value:
            return str(value)
    return "?"


def unmapped_lanes(rows: list[dict]) -> list[dict]:
    """Live rows carrying no lane_key, which cannot be checked for overlap."""
    return [r for r in rows
            if r.get("status") in ("approved", "draft", "in_review")
            and not (r.get("lane_key") or "")]


def differing_fields(a: dict, b: dict) -> list[str]:
    """Candidate dimensions that tell two overlapping rows apart.

    Only scalars are candidates. A nested list or dict is structure -- a
    schedule of charges, a table of container rates -- and reporting it as a
    possible key dimension buries the one scalar field that is the real answer.
    Prices and volume statistics are excluded for the same reason: prices are
    what is being compared, and volumes price nothing.
    """
    keys = (set(a) | set(b)) - NOT_A_DIMENSION
    out = []
    for k in keys:
        va, vb = a.get(k), b.get(k)
        if va == vb:
            continue
        if any(isinstance(v, (list, dict)) for v in (va, vb)):
            continue
        out.append(k)
    return sorted(out)


def cmd_list(rows: list[dict]) -> int:
    if not rows:
        print("no draft rows found -- nothing has been extracted yet")
        return 0
    by_carrier: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        by_carrier[r.get("carrier_id", "?")].append(r)

    print(f"{len(rows)} rate rows across {len(by_carrier)} carrier(s)\n")
    for carrier in sorted(by_carrier):
        print(f"{carrier}")
        seen = set()
        for r in sorted(by_carrier[carrier],
                        key=lambda x: (x.get("service", ""), x.get("lane_key") or "",
                                       str(x.get("effective_from", "")))):
            key = (r.get("service"), r.get("lane_key"), r.get("effective_from"),
                   r.get("effective_to"), r.get("status"))
            if key in seen:
                continue
            seen.add(key)
            lane = r.get("lane_key") or "(lane unmapped)"
            print(f"  {r.get('service',''):<10} {lane:<28} "
                  f"{r.get('effective_from','?')} .. {r.get('effective_to','?')}  "
                  f"[{r.get('status','draft')}]  {r.get('_file','')}")
        print()
    return 0


def recorded_rulesets(rows: list[dict], digest: str) -> set:
    """Ruleset versions recorded against this document, if any."""
    out = set()
    for r in rows:
        prov = r.get("provenance") or {}
        if str(prov.get("source_document_hash")) == digest:
            out.add(prov.get("ruleset_version"))
    return out


def cmd_seen(rows: list[dict], target: pathlib.Path) -> int:
    if not target.is_file():
        print(f"no such file: {target}", file=sys.stderr)
        return 2
    h = file_hash(target)
    hits = seen_hashes(rows).get(h)
    print(f"sha256: {h[:16]}…")
    if not hits:
        print("NOT SEEN — no draft row records this document hash")
        return 0

    print(f"ALREADY EXTRACTED — recorded in: {', '.join(sorted(set(hits)))}")

    # The document being the same does not mean the extraction is still current.
    # A taxonomy that has grown since leaves earlier rows carrying unparsed
    # remarks that are now typeable -- and an unparsed remark leaves its rate
    # unenforceable, so those rows can be approved and still cannot support a
    # dispute.
    states = {RS.describe(v)["status"] for v in recorded_rulesets(rows, h)}
    if states <= {"current"}:
        print("Extracted under the rules in force now, so re-extracting gains "
              "nothing. If this is a renewal, its validity period will differ — "
              "that is new rows plus a supersede, not a re-run.")
        return 0

    print()
    print("BUT the extraction rules have moved on since:")
    for v in sorted(recorded_rulesets(rows, h), key=lambda x: str(x)):
        print(f"  {RS.describe(v)['message']}")
    print()
    print("Re-extracting is worth it. The flow that keeps the store consistent:")
    print("  1. extract again into a NEW draft file")
    print("  2. python tools/review_rates.py supersede --file <old file> \\")
    print("       --reviewer <you> --reason 'superseded by re-extraction' --yes")
    print("Superseding rather than deleting keeps the audit trail: a past")
    print("verdict must still be traceable to the rows it was made against.")
    return 0


def cmd_covers(rows: list[dict], args) -> int:
    q = R.Query(
        carrier_as_billed="", entity_as_billed="",
        service=args.service, lane_key=args.lane, currency=args.currency,
        shipment_date=args.date, domain=args.domain,
        carrier_id=args.carrier, entity_id=args.entity,
    )
    out = R.resolve_rate(q, [to_rate_row(r) for r in rows])
    print(f"outcome: {out['outcome']}")
    if out["outcome"] == "resolved":
        print(f"covered by: {out['rate'].rate_card_id} "
              f"({out['rate'].effective_from} .. {out['rate'].effective_to}, "
              f"status {out['rate'].status})")
    else:
        if out.get("candidates"):
            print("candidates:", ", ".join(out["candidates"]))
        gap = out.get("gap") or {}
        if gap:
            print(f"gap: {gap.get('reason')}", end="")
            if gap.get("relaxed_dimension"):
                print(f" (missing dimension: {gap['relaxed_dimension']})", end="")
            print()
        print("\nNOT COVERED — this lane needs extracting, or its rates have lapsed.")
    return 0


def cmd_conflicts(rows: list[dict], explain: bool = False) -> int:
    pairs = find_conflicts(rows)
    live = [r for r in rows if r.get("status") in ("approved", "draft", "in_review")]
    dimensions = present_dimensions(live)
    if dimensions:
        print(f"Charge dimensions found on these rows, and included in the key: "
              f"{', '.join(dimensions)}\n")

    skipped = unmapped_lanes(rows)
    if skipped:
        print(f"{len(skipped)} row(s) have no lane_key and were NOT checked. An "
              "unmapped lane cannot be\ncompared: every such row would key on the "
              "same empty string and collide with\nevery other. Map them first "
              "(review_rates.py decisions shows lane_unmapped),\nthen run this "
              "again -- the overlap count is only meaningful once they are in.\n")

    if not pairs:
        print("no overlapping rows among the lanes that are mapped")
        return 1 if skipped else 0

    if explain:
        return _explain_conflicts(pairs)
    print(f"{len(pairs)} overlapping pair(s) — these make an invoice unresolvable, "
          "because resolution refuses to tie-break:\n")
    for a, b in pairs:
        lane = a.get("lane_key") or "(lane unmapped)"
        print(f"  {a.get('carrier_id')} / {a.get('service')} / {lane}")
        for r in (a, b):
            print(f"    {r.get('effective_from')} .. {r.get('effective_to')}  "
                  f"[{r.get('status','draft')}]  {r.get('_file','')}")
        print()
    print("Fix by superseding the older row: set its effective_to to the day "
          "before the newer one starts.")
    return 1


def _explain_conflicts(pairs) -> int:
    """Group overlaps by what distinguishes the two rows.

    Three outcomes, and they call for different fixes:
      nothing differs      true duplicates -- the same rows entered twice, or
                           the card itself repeats them
      a charge dimension   the key is missing a dimension; a MODEL fix, not a
                           data one, and the signature names which field
      something else       a genuine clash of two rates for one priced thing
    """
    signatures = collections.Counter()
    examples: dict[tuple, tuple] = {}
    for a, b in pairs:
        sig = tuple(differing_fields(a, b))
        signatures[sig] += 1
        examples.setdefault(sig, (a, b))

    print(f"{len(pairs)} overlapping pair(s), grouped by what tells the two "
          f"rows apart:\n")
    for sig, n in signatures.most_common():
        a, b = examples[sig]
        if not sig:
            print(f"  {n:>5} pairs   IDENTICAL apart from their validity period")
            print("              True duplicates. Either the same rows were "
                  "entered twice, or\n              the card itself repeats "
                  "them. Supersede the older set.")
        else:
            in_key = [f for f in sig if f in CHARGE_DIMENSIONS]
            print(f"  {n:>5} pairs   differ in: {', '.join(sig)}")
            if in_key:
                print(f"              {', '.join(in_key)} is a charge dimension "
                      "and is already in the key,\n              so these rows "
                      "also match on it. Look at the values below.")
            else:
                print("              None of these is in the resolution key. If "
                      "one of them should\n              be, that is a MODEL "
                      "fix -- the key is missing a dimension.")
        for row in (a, b):
            shown = {f: row.get(f) for f in sig} if sig else {}
            extra = f"  {shown}" if shown else ""
            print(f"                {row_label(row)}  "
                  f"{row.get('effective_from','?')}..{row.get('effective_to','?')}"
                  f"{extra}")
        print()
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR,
                    help="directory of extracted draft files (default: rate-drafts/)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="what has been extracted, by carrier")
    p_con = sub.add_parser("conflicts", help="overlapping validity on the same key")
    p_con.add_argument("--explain", action="store_true",
                       help="group overlaps by what tells the two rows apart")

    p_seen = sub.add_parser("seen", help="has this document been extracted before")
    p_seen.add_argument("file", type=pathlib.Path)

    p_cov = sub.add_parser("covers", help="is this lane covered on this date")
    p_cov.add_argument("--carrier", required=True)
    p_cov.add_argument("--entity", required=True)
    p_cov.add_argument("--service", required=True)
    p_cov.add_argument("--lane", required=True)
    p_cov.add_argument("--date", required=True, help="shipment date, YYYY-MM-DD")
    p_cov.add_argument("--currency", default="USD")
    p_cov.add_argument("--domain", default="logistics")

    args = ap.parse_args()
    rows = load_rows(args.dir)

    if args.cmd == "list":
        return cmd_list(rows)
    if args.cmd == "seen":
        return cmd_seen(rows, args.file)
    if args.cmd == "covers":
        return cmd_covers(rows, args)
    if args.cmd == "conflicts":
        return cmd_conflicts(rows, explain=getattr(args, "explain", False))
    return 2


if __name__ == "__main__":
    sys.exit(main())
