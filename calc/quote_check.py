"""Check the quote itself before an invoice is checked against it.

An invoice that equals its quote proves only that the carrier copied the quote.
If a line in the quote was mis-multiplied, or the quote prices a different port
than the one on the bill of lading, the totals still agree and the invoice
passes. So the quote is audited first: its own arithmetic, then whether it
prices the shipment that actually moved.

Three rules:

  - A check whose inputs are missing goes in `not_checked`. Silence would read
    as a pass.
  - A figure is recomputed from the numbers it was made from, never from
    another total, so one bad line is named rather than smeared over the sum.
  - Nothing here decides who is right. A quote for the wrong port may need a
    new quote or may be a typing error; both are a question for the carrier.

Same status as the other calc modules: it pins the rules for the flows.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
# One converted line may legitimately round the other way.
ROUNDING = CENT


class QuoteError(ValueError):
    """A quote figure that cannot be computed with."""


def _dec(value, what: str) -> Decimal:
    try:
        out = Decimal(str(value))
    except InvalidOperation:
        out = None
    if out is None or not out.is_finite():
        raise QuoteError(f"{what} is not a number: {value!r}")
    return out


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def _missing(*values) -> bool:
    return any(v is None or v == "" for v in values)


def check_arithmetic(quote: dict) -> dict:
    """Unit x quantity, currency conversion, then the sum. In that order."""
    findings, not_checked = [], []
    printed_sum = expected_sum = Decimal(0)
    printed_ok = expected_ok = True

    lines = quote.get("lines") or []
    if not lines:
        not_checked.append("lines: the quote carries no line items")
    fx = quote.get("fx_rate")
    for i, line in enumerate(lines, 1):
        name = str(line.get("item") or f"line {i}")
        unit, qty = line.get("unit_rate"), line.get("quantity")
        amount, converted = line.get("amount"), line.get("converted")

        expected = None
        if _missing(unit, qty):
            not_checked.append(f"{name}: no unit rate or quantity")
        else:
            expected = _cents(_dec(unit, f"{name} unit rate") * _dec(qty, f"{name} quantity"))
            if _missing(amount):
                not_checked.append(f"{name}: no line amount printed")
            else:
                _compare(findings, "line_arithmetic", name, _dec(amount, name),
                         expected, Decimal(0), f"{unit} x {qty}")

        # The column that adds up to the total: converted where there is one.
        printed = amount
        if not _missing(converted):
            printed = converted
            if _missing(fx):
                not_checked.append(f"{name}: converted, but the quote states no exchange rate")
                expected = None
            elif expected is not None:
                source = expected
                expected = _cents(source * _dec(fx, "exchange rate"))
                _compare(findings, "line_conversion", name, _dec(converted, name),
                         expected, ROUNDING, f"{source} x {fx}")

        if _missing(printed):
            printed_ok = False
        else:
            printed_sum += _dec(printed, name)
        if expected is None:
            expected_ok = False
        else:
            expected_sum += expected

    total = quote.get("total")
    if _missing(total):
        not_checked.append("total: none printed")
    elif lines and not printed_ok:
        not_checked.append("total: a line has no amount to add up")
    elif lines:
        _compare(findings, "total", "total", _dec(total, "total"), printed_sum,
                 Decimal(0), "sum of the printed lines")

    return {"findings": findings, "not_checked": not_checked,
            "corrected_total": str(expected_sum) if lines and expected_ok else None}


def _compare(findings: list, kind: str, item: str, printed: Decimal,
             expected: Decimal, tolerance: Decimal, basis: str) -> None:
    diff = printed - expected
    if abs(diff) > tolerance:
        findings.append({"kind": kind, "item": item, "printed": str(printed),
                         "expected": str(expected), "variance": str(diff),
                         "basis": basis})


# Quote field, shipment field, and what a mismatch is called.
SCOPE = (
    ("origin_port", "origin_port", "port_of_loading"),
    ("destination_port", "destination_port", "port_of_discharge"),
    ("container_type", "container_type", "container_type"),
    ("container_count", "container_count", "container_count"),
)


def _same(a, b) -> bool:
    return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def check_scope(quote: dict, shipment: dict) -> dict:
    """Does this quote price the shipment that moved?

    Ports are compared as codes (DEHAM), so map them with calc/lanes.py first.
    Take them from the bill of lading, not from the invoice being audited.
    """
    findings, not_checked = [], []
    for q_field, s_field, kind in SCOPE:
        q, s = quote.get(q_field), shipment.get(s_field)
        if _missing(q, s):
            side = "quote" if _missing(q) else "shipment documents"
            not_checked.append(f"{kind}: not stated in the {side}")
        elif not _same(q, s):
            findings.append({"kind": kind, "quoted": q, "actual": s})

    # ISO dates compare as text, the same way resolution compares them.
    shipped = shipment.get("shipment_date")
    start, end = quote.get("valid_from"), quote.get("valid_to")
    if _missing(shipped, end):
        not_checked.append("validity: no shipment date or no expiry date")
    elif str(shipped) > str(end):
        findings.append({"kind": "expired", "quoted": str(end), "actual": str(shipped)})
    if not _missing(shipped, start) and str(shipped) < str(start):
        findings.append({"kind": "not_yet_valid", "quoted": str(start),
                         "actual": str(shipped)})
    return {"findings": findings, "not_checked": not_checked}


def check_quote(quote: dict, shipment: dict) -> dict:
    """Both checks. `reliable` only when nothing was found AND nothing skipped."""
    a, s = check_arithmetic(quote), check_scope(quote, shipment)
    findings = a["findings"] + s["findings"]
    not_checked = a["not_checked"] + s["not_checked"]
    return {
        "outcome": "discrepancy" if findings else
                   "incomplete" if not_checked else "reliable",
        "findings": findings,
        "not_checked": not_checked,
        "corrected_total": a["corrected_total"],
    }
