"""Reference implementation of contract and rate resolution.

Same status as reference.py: NOT the production path. Production runs as the
ResolveCarrier / ResolveRate / RaiseGap agent flows inside the tenant. This
module pins the rules so they can be regression-tested for free, and so a
mismatch during in-tenant acceptance is attributable.

The governing principle, from docs/rate-resolution.md: refuse rather than
guess. A wrong rate match produces a confident wrong verdict on the whole
invoice, which is worse than no verdict at all. So resolution never picks the
newest, the cheapest or the closest candidate -- more than one survivor in the
highest-precedence layer is an escalation, not a tie-break.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

# Dimensions a rate row is keyed on. Order matters: see relax order below.
MATCH_DIMENSIONS = ("carrier_id", "entity_id", "service", "lane_key",
                    "origin_site_id", "currency")

# Which dimension to blame when the candidate set is empty. Relaxed one at a
# time, in this order, because the earlier ones are the common operational
# causes and make a more useful escalation message.
RELAX_ORDER = ("shipment_date", "lane_key", "origin_site_id", "service", "currency")

PENDING_STATUSES = ("draft", "in_review")

GAP_REASONS = (
    "no_carrier_alias", "no_contract", "no_lane", "no_service", "no_currency",
    "no_rate_for_date", "ambiguous", "draft_only", "rate_conflict",
    "no_surcharge_basis", "no_origin_site",
    # A rate exists for this carrier and entity, but no single dimension
    # explains the miss. Said separately from no_contract, which would send
    # someone looking for a contract that is on file.
    "several_mismatches",
    # The invoice cites a quote we hold, and that quote does not cover this
    # shipment: another port, another period.
    "quote_mismatch",
)


@dataclass(frozen=True)
class RateRow:
    rate_card_id: str
    carrier_id: str
    entity_id: str
    service: str
    lane_key: str
    currency: str
    effective_from: str          # ISO date, inclusive
    effective_to: str            # ISO date, inclusive
    precedence: int              # 10 spot quote, 20 contract annex, 30 tariff
    status: str = "approved"     # draft | in_review | approved | superseded | expired | rejected
    domain: str = "logistics"
    quote_ref: str | None = None
    # The site the cargo was picked up from, per design.md D1-6. None means the
    # row is not priced by site, which is how every row written before sites
    # existed stays resolvable. ORIGIN only: under CIF the seller's obligation
    # ends at the destination port, so there is no destination door to key on.
    origin_site_id: str | None = None


@dataclass(frozen=True)
class Query:
    carrier_as_billed: str
    entity_as_billed: str
    service: str
    lane_key: str
    currency: str
    shipment_date: str
    domain: str = "logistics"
    quote_ref: str | None = None
    charge_type: str = "freight"
    carrier_id: str | None = field(default=None)   # filled by resolve_carrier
    entity_id: str | None = field(default=None)
    # None means the invoice named no pickup site. It then matches only rows
    # that are themselves unsited -- never a sited one, because choosing among
    # Wuxi and Shanghai on an invoice that does not say would be the silent
    # mispricing sites exist to prevent.
    origin_site_id: str | None = field(default=None)


# --- ResolveCarrier ------------------------------------------------------------

def normalize(name: str) -> str:
    """Casefold and squeeze whitespace. Deliberately NOT fuzzy matching.

    An alias table that grows by one human confirmation is cheaper than a fuzzy
    match that silently maps an invoice to the wrong legal entity's contract.
    """
    return " ".join(name.split()).casefold()


def resolve_carrier(query: Query, carrier_aliases: dict, entity_aliases: dict) -> dict:
    """Map the names printed on the invoice to ids, or report the gap."""
    c = carrier_aliases.get(normalize(query.carrier_as_billed))
    e = entity_aliases.get(normalize(query.entity_as_billed))
    if c is None or e is None:
        return {
            "outcome": "no_carrier_alias",
            "missing": [n for n, v in (("carrier", c), ("entity", e)) if v is None],
            "carrier_id": c,
            "entity_id": e,
        }
    return {"outcome": "resolved", "carrier_id": c, "entity_id": e, "missing": []}


# --- ResolveRate ---------------------------------------------------------------

def _date_ok(row: RateRow, date: str) -> bool:
    return row.effective_from <= date <= row.effective_to


def _matches(row: RateRow, q: Query, ignore: str | None = None) -> bool:
    if row.domain != q.domain:
        return False
    checks = {
        "carrier_id": row.carrier_id == q.carrier_id,
        "entity_id": row.entity_id == q.entity_id,
        "service": row.service == q.service,
        "lane_key": row.lane_key == q.lane_key,
        "origin_site_id": row.origin_site_id == q.origin_site_id,
        "currency": row.currency == q.currency,
        "shipment_date": _date_ok(row, q.shipment_date),
    }
    if ignore:
        checks.pop(ignore, None)
    return all(checks.values())


def resolve_rate(q: Query, rows: list[RateRow]) -> dict:
    """Resolve to exactly one approved rate row, or describe the gap.

    Returns one of four outcomes: resolved, ambiguous, draft_only, no_match.
    """
    if q.carrier_id is None or q.entity_id is None:
        raise ValueError("resolve_carrier must run first")

    matched = [r for r in rows if r.status == "approved" and _matches(r, q)]
    pending = [r for r in rows if r.status in PENDING_STATUSES and _matches(r, q)]

    # A quote reference printed on the invoice pins that spot quote directly.
    if q.quote_ref:
        pinned = [r for r in matched if r.quote_ref == q.quote_ref]
        rivals = [r for r in pending if r.quote_ref == q.quote_ref]
        if len(pinned) == 1 and not rivals:
            return _resolved(pinned[0], matched, q, pinned_by_quote=True)
        if pinned:
            return _ambiguous(pinned, matched, q, rivals)
        # The invoice names the quote it was priced from. If we hold it and it
        # does not fit, that IS the finding; resolving to a contract rate
        # instead would check the invoice against a price nobody claimed.
        if not rivals:
            cited = [r for r in rows if r.quote_ref == q.quote_ref
                     and r.status in ("approved", *PENDING_STATUSES)
                     and _same_parties(r, q)]
            if cited:
                return _mismatch("quote_mismatch", cited, matched, q)

    # A spot quote is agreed for one shipment, so an UNREFERENCED one must not
    # win on precedence alone -- that would silently apply another shipment's
    # quote to this one. It is excluded from the candidates, but its existence
    # is itself the finding: the invoice may simply have omitted the reference,
    # and only a human can say which applies.
    unreferenced_quotes = [r for r in matched if r.quote_ref and r.quote_ref != q.quote_ref]
    approved = [r for r in matched if r not in unreferenced_quotes]

    counts = {}
    for r in matched:
        counts[r.precedence] = counts.get(r.precedence, 0) + 1

    # An unreviewed row that would compete if it were approved competes now.
    # Resolving past it is how approving half of an overlapping pair -- easy
    # when only one of the two carries a blocking flag -- turned a visible
    # ambiguity into a confident answer with no mention of the other price.
    # A pending row BELOW the winning layer could never win, so it is ignored.
    top = min((r.precedence for r in approved), default=None)
    rivals = [] if top is None else [
        r for r in pending
        if r.precedence <= top or (r.quote_ref and r.quote_ref != q.quote_ref)]

    if unreferenced_quotes and approved:
        out = _ambiguous(approved + unreferenced_quotes, matched, q, rivals)
        out["trace"]["unreferenced_quotes"] = sorted(r.rate_card_id for r in unreferenced_quotes)
        out["trace"]["note"] = (
            "a spot quote covers this lane and date but the invoice carries no "
            "quote reference; confirm which applies"
        )
        return out

    if approved:
        layer = [r for r in approved if r.precedence == top]
        if len(layer) == 1 and not rivals:
            return _resolved(layer[0], approved, q)
        return _ambiguous(layer, approved, q, rivals)

    # Nothing approved matched. Is something merely awaiting review?
    if pending:
        return {
            "outcome": "draft_only",
            "rate": None,
            "candidates": [r.rate_card_id for r in pending],
            "gap": _gap("draft_only", q),
            "trace": {"counts_by_layer": counts, "pending": len(pending)},
        }

    # Genuinely absent. Relax one dimension at a time to name what is missing.
    for dim in RELAX_ORDER:
        relaxed = [r for r in rows if r.status == "approved" and _matches(r, q, ignore=dim)]
        if relaxed:
            reason = {
                "shipment_date": "no_rate_for_date",
                "lane_key": "no_lane",
                "origin_site_id": "no_origin_site",
                "service": "no_service",
                "currency": "no_currency",
            }[dim]
            return {
                "outcome": "no_match",
                "rate": None,
                "candidates": [r.rate_card_id for r in relaxed],
                "gap": _gap(reason, q, relaxed_dimension=dim),
                "trace": {"counts_by_layer": counts, "relaxed_dimension": dim},
            }

    # No single dimension explains it. If this carrier and entity do have rates,
    # say which dimensions the nearest one misses on.
    on_file = [r for r in rows if r.status == "approved" and _same_parties(r, q)]
    if on_file:
        return _mismatch("several_mismatches", on_file, matched, q)

    return {
        "outcome": "no_match",
        "rate": None,
        "candidates": [],
        "gap": _gap("no_contract", q),
        "trace": {"counts_by_layer": counts},
    }


def _same_parties(row: RateRow, q: Query) -> bool:
    return (row.domain, row.carrier_id, row.entity_id) == (
        q.domain, q.carrier_id, q.entity_id)


def _mismatched(row: RateRow, q: Query) -> list[str]:
    """Every dimension on which this row misses the query, in RELAX_ORDER."""
    return [d for d in RELAX_ORDER
            if (not _date_ok(row, q.shipment_date) if d == "shipment_date"
                else getattr(row, d) != getattr(q, d))]


def _mismatch(reason: str, rows: list[RateRow], matched: list[RateRow],
              q: Query) -> dict:
    """A gap naming what the nearest rows miss on, and what they say instead."""
    misses = [(_mismatched(r, q), r) for r in rows]
    dims = min((m for m, _ in misses),
               key=lambda m: (len(m), [RELAX_ORDER.index(d) for d in m]))
    nearest = [r for m, r in misses if m == dims]
    counts = {}
    for r in matched:
        counts[r.precedence] = counts.get(r.precedence, 0) + 1
    return {
        "outcome": "no_match",
        "rate": None,
        "candidates": sorted(r.rate_card_id for r in nearest),
        "gap": _gap(reason, q, mismatched_dimensions=dims),
        "trace": {"counts_by_layer": counts, "mismatched_dimensions": dims},
    }


def _resolved(row: RateRow, approved: list[RateRow], q: Query,
              pinned_by_quote: bool = False) -> dict:
    counts = {}
    for r in approved:
        counts[r.precedence] = counts.get(r.precedence, 0) + 1
    return {
        "outcome": "resolved",
        "rate": row,
        "candidates": [],
        "gap": None,
        "trace": {
            "precedence_layer": row.precedence,
            "counts_by_layer": counts,
            "pinned_by_quote": pinned_by_quote,
        },
    }


def _ambiguous(layer: list[RateRow], approved: list[RateRow], q: Query,
               rivals: list[RateRow] = ()) -> dict:
    counts = {}
    for r in approved:
        counts[r.precedence] = counts.get(r.precedence, 0) + 1
    return {
        "outcome": "ambiguous",
        "rate": None,
        "candidates": sorted(r.rate_card_id for r in [*layer, *rivals]),
        # The rows themselves, for settle_by_amount. Ids are not enough: an
        # extraction can give every row of one card the same rate_card_id.
        "candidate_rows": [*layer, *rivals],
        "gap": _gap("ambiguous", q),
        "trace": {
            "precedence_layer": layer[0].precedence,
            "counts_by_layer": counts,
            "pending_candidates": sorted(r.rate_card_id for r in rivals),
        },
    }


def settle_by_amount(out: dict, price_of) -> dict:
    """Close an ambiguity whose candidates all price this invoice identically.

    Which row applies stops mattering once every one of them expects the same
    money, and asking a person to choose would only teach them to click past
    the question. This is NOT a tie-break: nothing is preferred, and any
    difference at all leaves the ambiguity standing.

    price_of(row) returns {charge: integer cents} for EVERY charge on the
    invoice, or None when the row cannot price all of them. Whole invoice, not
    freight alone: two rows can agree on freight and differ on pickup, and the
    row returned here goes on to be used for both. A row that cannot be priced
    blocks settlement -- unknown is not equal.
    """
    if out["outcome"] != "ambiguous":
        return out

    rows = out["candidate_rows"]
    prices = [price_of(r) for r in rows]
    for p in prices:
        if any(type(v) is not int for v in (p or {}).values()):
            raise ValueError("amounts must be integer cents; comparing floats "
                             "would decide equality on rounding noise")
    if not all(prices) or any(p != prices[0] for p in prices[1:]):
        return out

    # Cite a reviewed row. Every ambiguity contains at least one.
    cited = min((r for r in rows if r.status == "approved"),
                key=lambda r: (r.precedence, r.rate_card_id))
    return {
        "outcome": "resolved",
        "rate": cited,
        "candidates": [],
        "gap": None,
        "trace": {**out["trace"], "pinned_by_quote": False,
                  "settled_by": "same_amount",
                  "settled_candidates": out["candidates"],
                  "settled_amounts": prices[0]},
    }


# --- RaiseGap ------------------------------------------------------------------

def gap_key(reason: str, q: Query) -> str:
    """Stable dedup key for an escalation.

    Grouped by the GAP, never by the invoice: forty invoices hitting the same
    expired annex must produce one gap with hit_count 40, not forty emails.
    The date is bucketed to the month so one expiry does not shatter into a gap
    per day.
    """
    if reason not in GAP_REASONS:
        raise ValueError(f"unknown gap reason: {reason}")
    parts = (
        reason,
        q.domain,
        q.carrier_id or normalize(q.carrier_as_billed),
        q.entity_id or normalize(q.entity_as_billed),
        q.service,
        q.lane_key,
        q.origin_site_id or "",
        q.charge_type,
        q.shipment_date[:7],          # YYYY-MM
    )
    # Two different quotes that both miss one lane are two questions.
    if reason == "quote_mismatch":
        parts += (q.quote_ref or "",)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _gap(reason: str, q: Query, **extra) -> dict:
    return {"reason": reason, "gap_key": gap_key(reason, q), **extra}


OWNERS = {
    "no_rate_for_date": ("logistics_procurement", 1),
    "draft_only": ("rate_reviewer", 1),
    "no_carrier_alias": ("rate_entry", 2),
    "ambiguous": ("rate_reviewer", 2),
    "rate_conflict": ("rate_reviewer", 2),
    "no_surcharge_basis": ("rate_entry", 2),
    "no_contract": ("logistics_procurement", 3),
    "no_lane": ("logistics_procurement", 3),
    "no_origin_site": ("rate_entry", 2),
    "no_service": ("logistics_procurement", 3),
    "no_currency": ("logistics_procurement", 3),
    "several_mismatches": ("logistics_procurement", 3),
    "quote_mismatch": ("logistics_procurement", 2),
}


def route(reason: str) -> dict:
    """Owner and SLA in business days. Table lives in docs/rate-resolution.md."""
    owner, sla = OWNERS[reason]
    return {"owner": owner, "sla_business_days": sla}
