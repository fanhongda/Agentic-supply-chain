"""Audit one invoice against the rate rows that could price it.

Two things are kept apart in every line, because mixing them is what makes a
report misleading:

  comparison   what the arithmetic says: match, over, under, or None when there
               was nothing to compare with
  verdict      what may be claimed: ok, dispute or ask. An unreviewed row
               supports neither ok nor dispute, however well the figures agree.

Each line also carries reason codes. Across a batch those codes are the list of
what has to be standardised, which is worth as much as the verdicts.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import pricing as P

CENT = Decimal("0.01")


class InvoiceError(ValueError):
    """An invoice file that cannot be audited as written."""


def dec(value, what: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise InvoiceError(f"{what} is missing")
    try:
        out = Decimal(str(value))
    except InvalidOperation as exc:
        raise InvoiceError(f"{what} is not a number: {value!r}") from exc
    if not out.is_finite():
        raise InvoiceError(f"{what} is not a number: {value!r}")
    return out


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def fold(name: str) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", str(name).lower()).split())


def charge_types(line: dict, names: dict) -> list[str]:
    """What the card calls this line. Empty when nobody has mapped the name."""
    given = line.get("charge_type")
    if given:
        return [str(t).lower() for t in (given if isinstance(given, list) else [given])]
    found = names.get(fold(line.get("name", "")))
    if not found:
        return []
    return list(found) if isinstance(found, (list, tuple)) else [found]


def _expected(types: list[str], priced: dict) -> tuple[Decimal | None, str | None, list]:
    """The card's figure for a line covering these charges."""
    total, detail = Decimal(0), []
    for kind in types:
        got = priced.get(kind)
        if got is None:
            return None, "charge_not_on_card", [f"{kind} is not on the card row"]
        if got["outcome"] != "priced":
            return None, got["reason"], [f"{kind}: {got['detail'] or got['reason']}"]
        total += dec(got["expected"], kind)
        detail.append({"charge_type": kind, "expected": got["expected"], **got["trace"]})
    return total, None, detail


def _line(line: dict, invoice: dict, rows: list[dict], priced: list[dict],
          names: dict, seller_pays: list[str]) -> dict:
    name = line.get("name") or "?"
    billed = cents(dec(line.get("amount"), f"amount of {name}"))
    currency = line.get("currency") or invoice.get("currency")
    out = {"name": name, "charge_type": charge_types(line, names), "billed": billed,
           "currency": currency, "local_only": bool(line.get("local_only")),
           "expected": None, "variance": None,
           "comparison": None, "verdict": "ask", "reasons": [], "basis": [],
           "taxable": bool(line.get("taxable")), "human": line.get("human")}
    types = out["charge_type"]
    if not types:
        out["reasons"].append("charge_name_unknown")
        return out

    figures = []
    if not rows:
        out["reasons"].append(invoice.get("_no_row") or "no_rate_row")
    else:
        for row, table in zip(rows, priced):
            amount, why, detail = _expected(types, table)
            figures.append((amount, why, detail,
                            row.get("currency") or row.get("currency_code")))
        distinct = {(f[0], f[3]) for f in figures}
        amount, why, detail, card_currency = figures[0]
        if len(distinct) > 1:
            out["reasons"].append("several_rates")
            out["alternatives"] = [str(f[0]) if f[0] is not None else f[1]
                                   for f in figures]
        elif amount is None:
            if why == "charge_not_on_card" and \
                    any(t in (invoice.get("_unplaced") or ()) for t in types):
                why = "surcharge_scope_unclear"
            out["reasons"].append(why)
            out["basis"] = detail
        else:
            _compare(out, invoice, amount, detail, card_currency, rows)

    borne = [t for t in types if t in seller_pays]
    if borne and str(invoice.get("bill_to", "")).lower() == "buyer":
        out["reasons"].append("seller_pays_under_incoterm")
        on_card = any(f[0] is not None for f in figures)
        # Priced for this buyer on their own card: a question. Not priced: the
        # term is all there is to go on.
        if out["verdict"] != "dispute":
            out["verdict"] = "ask" if on_card or not rows else "dispute"
    return out


def _compare(out: dict, invoice: dict, amount: Decimal, detail: list,
             card_currency, rows: list[dict]) -> None:
    out["basis"] = detail
    rate, tolerance = Decimal(1), CENT
    if card_currency and out["currency"] and card_currency != out["currency"]:
        if invoice.get("exchange_rate") is None:
            out["reasons"].append("no_exchange_rate")
            out["expected_card_currency"] = f"{amount} {card_currency}"
            return
        rate = dec(invoice["exchange_rate"], "exchange_rate")
        # One minor unit on the card is worth `rate` of them on the invoice.
        tolerance = max(CENT, CENT * rate)
    elif not card_currency or not out["currency"]:
        out["reasons"].append("currency_not_stated")
        return
    out["expected"] = cents(amount * rate)
    out["variance"] = out["billed"] - out["expected"]
    if abs(out["variance"]) <= tolerance:
        out["comparison"] = "match"
    else:
        out["comparison"] = "over" if out["variance"] > 0 else "under"
        out["reasons"].append(f"{out['comparison']}_rate")
    if any(r.get("status", "draft") != "approved" for r in rows):
        out["reasons"].append("rate_not_reviewed")
    else:
        out["verdict"] = {"match": "ok", "over": "dispute",
                          "under": "ask"}[out["comparison"]]


def _tax(invoice: dict, lines: list[dict]) -> dict | None:
    tax = invoice.get("tax")
    if not tax:
        return None
    percent = dec(tax.get("percent"), "tax percent")
    amount = cents(dec(tax.get("amount"), "tax amount"))
    parts = int(tax.get("parts", 1))
    taxable = [ln for ln in lines if ln["taxable"]]
    if not taxable:
        return {"comparison": None, "verdict": "ask", "reasons": ["tax_base_not_stated"],
                "billed": amount, "expected": None, "at_stake": Decimal(0)}
    base = sum((ln["billed"] for ln in taxable), Decimal(0))
    expected = cents(base * percent / 100 / parts) * parts
    out = {"billed": amount, "expected": expected, "variance": amount - expected,
           "reasons": []}
    out["comparison"] = ("match" if abs(out["variance"]) <= CENT * parts
                         else "over" if out["variance"] > 0 else "under")
    if out["comparison"] != "match":
        out["reasons"].append("tax_arithmetic")
    over = sum((ln["variance"] for ln in taxable if ln["comparison"] == "over"), Decimal(0))
    out["at_stake"] = cents(over * percent / 100)
    # Correct arithmetic on a doubtful base is not a correct tax.
    if out["comparison"] == "over":
        out["verdict"] = "dispute"
    elif out["comparison"] == "match" and all(ln["verdict"] == "ok" for ln in taxable):
        out["verdict"] = "ok"
    else:
        out["verdict"] = "ask"
        if out["comparison"] == "match":
            out["reasons"].append("tax_base_open")
    return out


def _fx(invoice: dict, lines: list[dict]) -> dict | None:
    used, reference = invoice.get("exchange_rate"), invoice.get("reference_rate")
    if used is None:
        return None
    if reference is None:
        return {"rate": dec(used, "exchange_rate"), "reasons": ["exchange_rate_not_verified"]}
    used, reference = dec(used, "exchange_rate"), dec(reference, "reference_rate")
    if used <= 0 or reference <= 0:
        raise InvoiceError("an exchange rate must be positive")
    percent = (used / reference - 1) * 100
    in_local = sum((ln["billed"] for ln in lines
                    if ln["currency"] == invoice.get("currency")
                    and not ln.get("local_only")), Decimal(0))
    return {"rate": used, "reference": reference, "percent": cents(percent),
            "amount": cents(in_local * (1 - reference / used)),
            "reasons": ["exchange_rate_markup"] if percent > 0 else []}


def audit(invoice: dict, rows: list[dict], surcharges: list[dict],
          names: dict, incoterms: dict) -> dict:
    """Audit one invoice. `rows` are the live rows in force on its lane."""
    if not invoice.get("lines"):
        raise InvoiceError("the invoice has no lines")
    measures = invoice.get("measures") or {}
    priced = [P.price_row(r, measures, surcharges) for r in rows]
    term = str(invoice.get("incoterm") or "").split()
    seller_pays = incoterms.get(term[0].upper(), []) if term else []

    lines = [_line(ln, invoice, rows, priced, names, seller_pays)
             for ln in invoice["lines"]]
    tax = _tax(invoice, lines)
    reasons = []
    if not term:
        reasons.append("no_incoterm")
    elif term[0].upper() not in incoterms:
        reasons.append("incoterm_unknown")

    if invoice.get("total") is not None:
        same = {ln["currency"] for ln in lines} == {invoice.get("currency")}
        summed = sum((ln["billed"] for ln in lines), Decimal(0)) + (tax["billed"] if tax else 0)
        if not same:
            reasons.append("total_not_checked")
        elif abs(summed - dec(invoice["total"], "total")) > CENT:
            reasons.append("total_does_not_add_up")

    fx = _fx(invoice, lines)
    over = sum((ln["variance"] for ln in lines if ln["comparison"] == "over"), Decimal(0))
    over += tax["at_stake"] if tax else 0
    verdicts = {ln["verdict"] for ln in lines} | ({tax["verdict"]} if tax else set())
    if "dispute" in verdicts or "total_does_not_add_up" in reasons:
        verdict = "dispute"
    elif verdicts == {"ok"} and not reasons and not (fx and fx["reasons"]):
        verdict = "ok"
    else:
        verdict = "ask"
    return {"invoice_no": invoice.get("invoice_no"), "verdict": verdict,
            "lines": lines, "tax": tax, "fx": fx,
            "over_total": over, "reasons": reasons, "rows": rows,
            "currency": invoice.get("currency")}


def leaning(line: dict) -> str:
    """What the figures point to, before anyone has reviewed the rates.

    For scoring a trial only. It must never be reported as a verdict.
    """
    if line["verdict"] == "dispute" or line["comparison"] == "over":
        return "dispute"
    if line["comparison"] == "match" and "seller_pays_under_incoterm" not in line["reasons"]:
        return "ok"
    return "ask"
