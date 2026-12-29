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
import datetime as dt
import hashlib
import pathlib
import re
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
sys.path.insert(0, str(ROOT / "calc"))

import lanes as L  # noqa: E402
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
        origin_site_id=item.get("origin_site_id"),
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
            row.lane_key, row.origin_site_id or "", row.currency, row.precedence)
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


# Fields that can carry a place, so a reviewer can see what the cell held even
# though lane_key never got written.
# Place fields are DISCOVERED from the rows, not listed. Every forwarder's
# extraction names them differently -- quoted_origin_port_code here,
# origin_port_code or port_of_loading there -- and a hardcoded list silently
# reports "no place data" for the ones it does not know. That is
# indistinguishable in the output from an extraction that really wrote no
# port, and reading one as the other blames a profile for a gap in this tool.
PLACE_TOKENS = {"port", "ports", "origin", "destination", "dest", "pol", "pod",
                "city", "place", "location", "terminal", "airport", "loading",
                "discharge", "pickup", "delivery", "from", "via", "country"}


def is_place_field(name: str) -> bool:
    """True when a field name reads as naming a place."""
    if name in COMPOSITE_FIELDS or name in NOT_A_DIMENSION:
        return False
    return any(t in PLACE_TOKENS for t in re.split(r"[^a-z0-9]+", name.lower()))


def place_fields(rows: list[dict]) -> list[str]:
    names = {k for r in rows for k, v in r.items()
             if not isinstance(v, (list, dict)) and v not in (None, "")}
    return sorted(n for n in names if is_place_field(n))


# The row's own skeleton. Listing these back drowns the one unfamiliar field
# name that is the actual lead.
STRUCTURAL_FIELDS = {"carrier_id", "entity_id", "service", "currency",
                     "precedence", "domain", "lane_key", "quote_ref"}


def other_scalar_fields(rows: list[dict]) -> list[str]:
    """What these rows DO carry, for when nothing reads as a place."""
    names = {k for r in rows for k, v in r.items()
             if not isinstance(v, (list, dict)) and v not in (None, "")}
    return sorted(n for n in names
                  if not is_place_field(n) and n not in NOT_A_DIMENSION
                  and n not in COMPOSITE_FIELDS and n not in STRUCTURAL_FIELDS)

# Row identity, not places: shown so a reviewer can find the rows in the source
# workbook, and because the broken code is often only visible here.
COMPOSITE_FIELDS = ("unique_lane_id", "lane", "lane_raw", "rate_card_id")

# Which code shape a lane of this service needs, per calc/lanes.py.
SERVICE_LANE_TYPE = {"FCL": "port_pair", "LCL": "port_pair", "SEA": "port_pair",
                     "AIR": "airport_pair", "EXPRESS": "zone"}

RE_JUNK = re.compile(r"^[\W\d_]*$")


def classify_place(value: str, service: str = "") -> tuple[str, str]:
    """What kind of problem this value is, and what fixes it.

    Four kinds, and conflating them is expensive. A code written loosely is a
    safe mapping. A city name is NOT: folding it to the port it sails from
    throws away the origin that prices the drayage, which is the very gap
    section 7c item 2 describes. Junk is not a mapping question at all -- the
    extraction took the wrong column. And a value that is ALREADY valid has to
    say so, or a reviewer goes looking in the wrong field: a row can be
    unmapped because of its destination while its origin is perfectly fine.
    """
    raw = str(value or "").strip()
    if not raw or RE_JUNK.match(raw):
        return ("EXTRACTION DEFECT",
                "the cell holds no place at all -- go and look at the source "
                "column, this is not something a mapping can fix")

    code = L._clean(raw)
    lane_type = SERVICE_LANE_TYPE.get(str(service).upper())
    pattern = L.VALIDATORS.get(lane_type, (None, ""))[0] if lane_type else None

    if pattern is not None and pattern.match(code):
        return ("ALREADY VALID",
                "a correct code for this service -- NOT what is blocking these "
                "rows. Look at the other end of the lane")

    if L.RE_UNLOCODE.match(code) or L.RE_IATA.match(code):
        return ("LOOSE CODE",
                "a real code in the wrong shape for this service (NSA for "
                "INNSA, SHA for CNSHA). Safe to map: same place, right spelling")

    if not code.isalnum():
        return ("EXTRACTION DEFECT",
                "a place name with something else stuck to it (a rate type, a "
                "footnote marker) -- fix the profile and re-extract, do not map it")

    return ("PLACE NAME",
            "a city, not a port. Mapping it to the port it sails from DISCARDS "
            "the origin that prices the pre-carriage -- see docs/rate-intake.md "
            "section 7c item 2 before deciding")


def cmd_unmapped(rows: list[dict]) -> int:
    """Which forwarder, which file, and what the cell actually held."""
    skipped = unmapped_lanes(rows)
    if not skipped:
        print("every live row has a lane_key")
        return 0

    by_source: dict[tuple, list[dict]] = collections.defaultdict(list)
    for r in skipped:
        by_source[(r.get("carrier_id", "?"), r.get("entity_id", "?"),
                   r.get("_file", "?"))].append(r)

    print(f"{len(skipped)} row(s) with no lane_key, across "
          f"{len(by_source)} source(s).\n")

    for (carrier, entity, source) in sorted(by_source):
        members = by_source[(carrier, entity, source)]
        print(f"{carrier} / {entity}   {len(members)} row(s)   {source}")

        values: dict[tuple, int] = collections.Counter()
        for r in members:
            for field in place_fields(members):
                v = r.get(field)
                if v not in (None, "") and not isinstance(v, (list, dict)):
                    values[(field, str(v), str(r.get("service", "")))] += 1

        if not values:
            others = other_scalar_fields(members)
            print("\n  No field here reads as a place. That is NOT the same as "
                  "the extraction\n  having written no port -- it may name the "
                  "field something unrecognised.\n  These rows carry: "
                  + (", ".join(others) if others else "no scalar fields at all"))
            print("  Check the source against these before blaming the profile.")

        kinds: dict[tuple, list] = collections.defaultdict(list)
        for (field, value, service), n in values.items():
            kinds[classify_place(value, service)].append((field, value, n))

        for (kind, advice) in sorted(kinds):
            print(f"\n  {kind}: {advice}")
            for field, value, n in sorted(kinds[(kind, advice)],
                                          key=lambda x: (-x[2], x[1]))[:12]:
                print(f"      {n:>5} rows   {field} = {value!r}")
            extra = len(kinds[(kind, advice)]) - 12
            if extra > 0:
                print(f"            ... and {extra} more distinct value(s)")

        # The broken code is often only inside a composite id, never written to
        # a place field of its own. Without this a reviewer is told rows are
        # unmapped and given nothing to go and look at.
        composites = sorted({str(r.get(f)) for f in COMPOSITE_FIELDS
                             for r in members if r.get(f)})
        if composites:
            print(f"\n  row identity, for finding these in the source "
                  f"({len(composites)} distinct):")
            for c in composites[:6]:
                print(f"            {c}")
            if len(composites) > 6:
                print(f"            ... and {len(composites) - 6} more")
        print()

    print("These rows are NOT counted in `conflicts`: an unmapped lane cannot be "
          "compared.\nResolve them before reading any overlap number.")
    return 1


# Legal-form tokens. Stripped only to decide whether two ids NAME THE SAME
# COMPANY -- never to rewrite an id. "international", "group" and "holdings"
# are deliberately absent: they are part of a name, not a legal form, and
# stripping them would merge companies that are genuinely different.
LEGAL_FORMS = {
    "ltd", "limited", "llc", "inc", "incorporated", "corp", "corporation",
    "co", "company", "plc", "pte", "pvt", "private", "gmbh", "ag", "sa", "sas",
    "bv", "nv", "sdn", "bhd", "kk", "srl", "spa", "ab", "oy", "oyj", "aps",
    "pty", "lp", "llp", "kg",
}


def entity_core(entity_id: str) -> str:
    """The company an id names, with legal-form tokens removed."""
    tokens = re.split(r"[^a-z0-9]+", str(entity_id).lower())
    return " ".join(t for t in tokens if t and t not in LEGAL_FORMS)


def _near(a: str, b: str) -> bool:
    """True when one edit separates a from b."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    for i in range(len(b)):                       # b with one character dropped
        if a == b[:i] + b[i + 1:]:
            return True
    return a == b or (len(a) == len(b) and
                      sum(x != y for x, y in zip(a, b)) == 1)


# Below this, edit distance says nothing: every two-letter string is one edit
# from dozens of others, so "hk" (Hong Kong) reads as a typo for "kk".
MIN_TYPO_LENGTH = 3


def suffix_typos(entity_id: str) -> list[str]:
    """Tokens one edit away from a legal form, e.g. 'ltrd' for 'ltd'.

    Only for an id that carries no valid legal form. One that already reads
    "pte ltd" is not missing one, so a later token near a form -- "eas" beside
    "sas" -- is a business unit, not a misspelling. Without that test the check
    reports a company's own divisions as typos.
    """
    tokens = [t for t in re.split(r"[^a-z0-9]+", str(entity_id).lower()) if t]
    if any(t in LEGAL_FORMS for t in tokens):
        return []
    return [t for t in tokens
            if len(t) >= MIN_TYPO_LENGTH
            and any(_near(t, f) for f in LEGAL_FORMS
                    if len(f) >= MIN_TYPO_LENGTH)]


def cmd_entities(rows: list[dict]) -> int:
    """Entity ids that probably name one company written several ways.

    entity_id is an exact-match dimension in calc/resolution.py, so two
    spellings are two companies. Rates filed under one are invisible to an
    invoice billed under the other, and -- worse -- the same lane under both
    spellings is never seen as a conflict, because the rows do not share a key.
    That is how two different prices for one lane survive every check.
    """
    seen: dict[str, set] = collections.defaultdict(set)
    carriers: dict[str, set] = collections.defaultdict(set)
    counts: collections.Counter = collections.Counter()
    for r in rows:
        eid = r.get("entity_id")
        if not eid:
            continue
        seen[entity_core(eid)].add(str(eid))
        carriers[str(eid)].add(str(r.get("carrier_id", "?")))
        counts[str(eid)] += 1

    split = {core: ids for core, ids in seen.items() if len(ids) > 1}
    typos = sorted({eid for eid in counts if suffix_typos(eid)})

    if not split and not typos:
        print(f"{len(counts)} entity id(s), no duplicate spellings found")
        return 0

    for core, ids in sorted(split.items()):
        print(f"SPLIT ENTITY: {len(ids)} spellings of {core!r}")
        for eid in sorted(ids):
            print(f"      {counts[eid]:>5} rows   {eid}   "
                  f"[{', '.join(sorted(carriers[eid]))}]")
        print("      entity_id is matched exactly, so these are different "
              "companies to\n      resolution. Pick one spelling and supersede "
              "the rows under the others.\n")

    for eid in typos:
        print(f"SUFFIX TYPO: {eid}   ({', '.join(suffix_typos(eid))})")
        print(f"      {counts[eid]:>5} rows. One character from a real legal "
              "form, and this id carries\n      no valid one. If it is a "
              "misspelling, an invoice will spell it correctly\n      and match "
              "nothing.\n")

    return 1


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


# Who touched the row and where it is filed. Differing here says nothing about
# whether two rows are the same rate.
BOOKKEEPING = {"rate_card_id", "provenance", "_file", "status", "flags",
               "effective_from", "effective_to", "review_note", "reviewed_by",
               "reviewed_on", "submitted_by", "extracted_at"}


def prices_differ(a: dict, b: dict) -> bool:
    return any((a.get(f) or None) != (b.get(f) or None) for f in PRICE_FIELDS)


def unlisted_differences(a: dict, b: dict) -> list[str]:
    """Differences that differing_fields leaves out on purpose.

    Nested fields, conditions and volumes are not candidate key dimensions, but
    a report that stays silent about them reads as if they matched.
    """
    skip = BOOKKEEPING | PRICE_FIELDS | set(differing_fields(a, b))
    return sorted(k for k in (set(a) | set(b)) - skip
                  if (a.get(k) or None) != (b.get(k) or None))


def lane_contrast(a: dict, b: dict) -> str | None:
    """The part of two lane ids that differs, e.g. `Mumbai <> Pune`.

    Shared segments are trimmed from both ends rather than parsed into origin
    and destination: place names and consignees contain hyphens, so a parse
    would be a guess. A person reading the contrast can tell at a glance.
    """
    va, vb = a.get("unique_lane_id"), b.get("unique_lane_id")
    if not va or not vb or va == vb:
        return None
    # AIR_Wuxi-CN-... : the service is joined on with an underscore.
    ta = str(va).replace("_", "-", 1).split("-")
    tb = str(vb).replace("_", "-", 1).split("-")
    while len(ta) > 1 and len(tb) > 1 and ta[0] == tb[0]:
        ta, tb = ta[1:], tb[1:]
    while len(ta) > 1 and len(tb) > 1 and ta[-1] == tb[-1]:
        ta, tb = ta[:-1], tb[:-1]
    return " <> ".join(sorted(("-".join(ta), "-".join(tb))))


MAX_CONTRASTS = 15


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


MAX_SHOWN = 10


def in_force(row: dict, date: str) -> bool | None:
    """Whether a row covers the date. None when it states no usable validity."""
    start, end = (str(row.get(f) or "")[:10] for f in ("effective_from", "effective_to"))
    try:
        return (dt.date.fromisoformat(start) <= dt.date.fromisoformat(date)
                <= dt.date.fromisoformat(end))
    except ValueError:
        return None


def find_rows(rows: list[dict], carrier: str, service: str | None = None,
              lane: str | None = None, text: list[str] | None = None) -> list[dict]:
    """Live rows for a carrier on a lane, as extracted. Never a fuzzy match.

    `lane` is the exact key. `text` is words that must all appear in what the
    card called the lane, which is how a row whose lane was never mapped is
    found at all.
    """
    out = []
    for r in rows:
        if r.get("status", "draft") not in ("draft", "in_review", "approved"):
            continue
        if carrier.lower() not in str(r.get("carrier_id") or "").lower():
            continue
        if service and service.upper() != str(r.get("service") or "").upper():
            continue
        if lane and lane.upper() != str(r.get("lane_key") or "").upper():
            continue
        named = " ".join(str(v) for k, v in r.items()
                         if v and not isinstance(v, (dict, list))
                         and (k == "lane_key" or set(re.split(r"[^a-z]+", k.lower()))
                              & (PLACE_TOKENS | {"lane"}))).lower()
        if any(t.lower() not in named for t in text or []):
            continue
        out.append(r)
    return out


def cmd_show(rows: list[dict], args) -> int:
    """Print what was extracted for one lane, prices and source included."""
    if not (args.lane or args.text):
        print("say which lane: --lane OSL-GRU, or --text Oslo Paulo",
              file=sys.stderr)
        return 2
    try:
        dt.date.fromisoformat(args.date)
    except ValueError:
        print(f"--date must be YYYY-MM-DD, not {args.date!r}", file=sys.stderr)
        return 2
    hits = find_rows(rows, args.carrier, args.service, args.lane, args.text)
    if not hits:
        print("NO ROW for that carrier and lane.")
        same = find_rows(rows, args.carrier, args.service)
        if not same:
            print("Nothing for that carrier and service either. Carriers on file: "
                  + ", ".join(sorted({str(r.get("carrier_id")) for r in rows})))
        elif args.lane:
            blank = sum(not r.get("lane_key") for r in same)
            print(f"{len(same)} row(s) for that carrier and service on other lanes, "
                  f"{blank} of them with no lane_key.\nTry --text with the place "
                  "names, which also finds unmapped rows.")
        return 1

    covering = [r for r in hits if in_force(r, args.date)]
    unknown = [r for r in hits if in_force(r, args.date) is None]
    print(f"{len(hits)} row(s) on that lane; {len(covering)} in force on {args.date}")
    if unknown:
        print(f"{len(unknown)} state no usable validity, so whether they apply is "
              "not known")
    if not covering:
        print("NOT IN FORCE on that date. The rows below must not price this shipment.")
    if len(covering) > 1:
        print("More than one is in force. Do not pick one: say what tells them "
              "apart and\nask which applies.")
    shown = covering or hits
    if any(r.get("status", "draft") != "approved" for r in shown):
        print("Rows marked draft were extracted by a model and nobody has checked "
              "them.\nCompare with the source document before disputing a charge.")
    for r in shown[:MAX_SHOWN]:
        print(f"\n===== {r.get('_file', '')}  [{r.get('status', 'draft')}]  "
              f"{r.get('effective_from', '?')} .. {r.get('effective_to', '?')}")
        print(yaml.safe_dump({k: v for k, v in r.items() if not k.startswith("_")},
                             sort_keys=False, allow_unicode=True, default_flow_style=False,
                             width=100).rstrip())
    if len(shown) > MAX_SHOWN:
        print(f"\n... and {len(shown) - MAX_SHOWN} more. Narrow it with --service "
              "or --text.")
    return 0 if covering else 1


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
      nothing differs      true duplicates if the prices agree too; if they do
                           not, two prices for one lane and one of them is wrong
      a charge dimension   the key is missing a dimension; a MODEL fix, not a
                           data one, and the signature names which field
      something else       a genuine clash of two rates for one priced thing
    """
    signatures = collections.Counter()
    examples: dict[tuple, tuple] = {}
    members: dict[tuple, list] = collections.defaultdict(list)
    for a, b in pairs:
        sig = tuple(differing_fields(a, b))
        signatures[sig] += 1
        members[sig].append((a, b))
        examples.setdefault(sig, (a, b))

    print(f"{len(pairs)} overlapping pair(s), grouped by what tells the two "
          f"rows apart:\n")
    for sig, n in signatures.most_common():
        a, b = examples[sig]
        repriced = [p for p in members[sig] if prices_differ(*p)]
        unlisted = collections.Counter(
            f for p in members[sig] for f in unlisted_differences(*p))
        if not sig:
            print(f"  {n:>5} pairs   nothing but price, validity or detail "
                  "tells them apart")
            if repriced:
                # Show one that is NOT a duplicate; that is the one to decide.
                a, b = repriced[0]
                print(f"              {len(repriced)} of them carry DIFFERENT "
                      "PRICES and are not duplicates: find out\n              "
                      "which one is in force before superseding either.")
            twins = sum(not prices_differ(*p) and not unlisted_differences(*p)
                        for p in members[sig])
            if twins:
                print(f"              {twins} are true duplicates: entered "
                      "twice, or repeated in the card.")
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
        print(f"              prices: same in {n - len(repriced)}, "
              f"different in {len(repriced)}")
        if unlisted:
            print("              also differ, not as key candidates: "
                  + ", ".join(f"{f} ({c})" for f, c in unlisted.most_common()))
        contrasts = collections.Counter(
            c for c in (lane_contrast(*p) for p in members[sig]) if c)
        if contrasts:
            print("              what differs in the lane:")
            for text, c in contrasts.most_common(MAX_CONTRASTS):
                print(f"                {c:>4}  {text}")
            if len(contrasts) > MAX_CONTRASTS:
                print(f"                      ... and "
                      f"{len(contrasts) - MAX_CONTRASTS} more")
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
    sub.add_parser("entities", help="entity ids that name one company "
                                    "written several ways")
    sub.add_parser("unmapped", help="rows with no lane_key: which forwarder, "
                                    "which file, what the cell held")
    p_con = sub.add_parser("conflicts", help="overlapping validity on the same key")
    p_con.add_argument("--explain", action="store_true",
                       help="group overlaps by what tells the two rows apart")

    p_seen = sub.add_parser("seen", help="has this document been extracted before")
    p_seen.add_argument("file", type=pathlib.Path)

    p_show = sub.add_parser("show", help="the extracted rates for one lane, "
                                         "prices and source included")
    p_show.add_argument("--carrier", required=True,
                        help="carrier id as `list` prints it, or part of it")
    p_show.add_argument("--service", help="AIR, LCL, FCL ...")
    p_show.add_argument("--lane", help="exact lane key, e.g. OSL-GRU")
    p_show.add_argument("--text", nargs="+",
                        help="words the card uses for the lane; all must appear")
    p_show.add_argument("--date", required=True, help="shipment date, YYYY-MM-DD")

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
    if args.cmd == "show":
        return cmd_show(rows, args)
    if args.cmd == "covers":
        return cmd_covers(rows, args)
    if args.cmd == "entities":
        return cmd_entities(rows)
    if args.cmd == "unmapped":
        return cmd_unmapped(rows)
    if args.cmd == "conflicts":
        return cmd_conflicts(rows, explain=getattr(args, "explain", False))
    return 2


if __name__ == "__main__":
    sys.exit(main())
