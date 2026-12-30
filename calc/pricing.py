"""What a rate card row says a shipment should cost, charge by charge.

The row shapes handled here are the ones extraction actually produces: a freight
price (a weight ladder, a price per container, or a price per W/M) and a list of
local charges, each with its own basis.

One rule runs through all of it: a charge is priced only when the basis, the
price and the quantity are all known. Otherwise the result says which one is
missing. A zero is not a price until the card says what zero means.
"""
from __future__ import annotations

import re

import conditions as C
import reference as REF

# One container, two spellings. Not a guess: HC and HQ are the same box, and a
# "20FT" column on a rate card is the standard dry one.
CONTAINER_ALIASES = {
    "20FT": "20GP", "20DC": "20GP", "20DV": "20GP", "20'": "20GP",
    "40FT": "40GP", "40DC": "40GP", "40DV": "40GP", "40'": "40GP",
    "40HQ": "40HC", "40'HQ": "40HC", "40'HC": "40HC", "45HQ": "45HC",
}

DAILY = {
    "per_container_per_day": "container",
    "per_kg_per_day": "billed_weight_kg",
    "per_revenue_ton_per_day": "revenue_tons",
}


def container(code: str) -> str:
    code = re.sub(r"\s+", "", str(code)).upper()
    return CONTAINER_ALIASES.get(code, code)


class _Unpriced(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def _number(value, what: str) -> float:
    if value is None or value == "":
        raise _Unpriced("no_price", f"the card gives no {what}")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Unpriced("unreadable_price", f"{what} is {value!r}")
    if value < 0:
        raise _Unpriced("negative_price", f"{what} is {value}")
    return value


def _measure(measures: dict, name: str) -> float:
    value = measures.get(name)
    if value is None:
        raise _Unpriced("missing_measure", name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise _Unpriced("missing_measure", f"{name} is {value!r}")
    return value


def _times(rate: float, quantity: float) -> int:
    """Rate x quantity in cents, on integers."""
    return REF.ceil_div(REF.to_milli(quantity) * REF.to_rate(rate), 100_000)


def _containers(prices, measures: dict, field: str | None = None) -> tuple[int, dict]:
    """Cents for the containers shipped, from a map or a list of prices."""
    shipped = measures.get("containers")
    if not shipped:
        raise _Unpriced("missing_measure", "containers")
    if isinstance(prices, list):
        prices = {p.get("container_type"): p.get(field) for p in prices}
    table = {container(k): v for k, v in (prices or {}).items()}
    cents, used = 0, {}
    for code, count in shipped.items():
        kind = container(code)
        if kind not in table:
            raise _Unpriced("no_price", f"no price for container {kind}")
        price = _number(table[kind], f"{kind} price")
        cents += _times(price, count)
        used[kind] = {"count": count, "rate": price}
    return cents, used


def _amount(charge: dict, m: dict) -> tuple[int, dict]:
    basis = charge.get("basis")
    if not basis:
        raise _Unpriced("no_basis", "the card row states no charge basis")

    if basis in ("per_kg_plus_minimum", "per_revenue_ton_plus_minimum"):
        # "Plus" is how the columns sit on the card, not an addition: the charge
        # is the greater of the two. Forwarders print it that way on the invoice.
        field, measure = (("per_kg", "billed_weight_kg") if basis.startswith("per_kg")
                          else ("per_wm", "revenue_tons"))
        rate = _number(charge.get(field), field)
        minimum = REF.to_cents(_number(charge.get("minimum") or 0, "minimum"))
        if rate == 0:
            return minimum, {"minimum": charge.get("minimum")}
        quantity = _measure(m, measure)
        cents = _times(rate, quantity)
        return max(cents, minimum), {
            "rate": rate, "quantity": quantity, "unit": measure,
            "minimum": charge.get("minimum"), "minimum_applied": minimum > cents}

    if basis in ("per_shipment", "per_awb", "per_bl"):
        value = _number(charge.get("value"), "value")
        return REF.to_cents(value), {"rate": value, "quantity": 1, "unit": basis}

    if basis == "per_container" and charge.get("container_rates") is not None:
        cents, used = _containers(charge["container_rates"], m)
        return cents, {"containers": used}

    if basis in DAILY:
        days = (m.get("days") or {}).get(charge.get("charge_type"))
        if days is None:
            raise _Unpriced("missing_measure",
                            f"days of {charge.get('charge_type')}")
        free = charge.get("free_days")
        if free is None:
            raise _Unpriced("free_time_unclear",
                            f"free time reads {charge.get('free_days_raw')!r}")
        chargeable = max(0, days - free)
        if DAILY[basis] == "container":
            cents, used = _containers(charge.get("container_rates"), m)
            return cents * chargeable, {"containers": used, "days": chargeable}
        key = "per_kg_per_day" if basis == "per_kg_per_day" else "per_wm_per_day"
        rate = _number(charge.get(key), key)
        quantity = _measure(m, DAILY[basis])
        return (_times(rate, quantity) * chargeable,
                {"rate": rate, "quantity": quantity, "days": chargeable})

    if basis in ("per_kg", "per_cbm", "per_revenue_ton", "per_teu"):
        measure = {"per_kg": "billed_weight_kg", "per_cbm": "volume_cbm",
                   "per_revenue_ton": "revenue_tons", "per_teu": "teu"}[basis]
        field = next((f for f in ("value", "per_kg", "per_wm") if f in charge), "value")
        rate = _number(charge.get(field), field)
        quantity = _measure(m, measure)
        cents = _times(rate, quantity)
        minimum = REF.to_cents(_number(charge.get("minimum") or 0, "minimum"))
        return max(cents, minimum), {"rate": rate, "quantity": quantity,
                                     "unit": measure,
                                     "minimum_applied": minimum > cents}

    raise _Unpriced("basis_not_supported", str(basis))


def price_charge(charge: dict, measures: dict, conditions=()) -> dict:
    """One charge on the card, priced for this shipment.

    outcome is `priced` or `not_priced`; reason names what is missing.
    """
    kind = charge.get("charge_type")
    out = {"charge_type": kind, "outcome": "not_priced", "expected": None,
           "currency": charge.get("currency"), "reason": None, "detail": "",
           "trace": {"basis": charge.get("basis")}}
    try:
        cents, trace = _amount(charge, measures)
    except _Unpriced as exc:
        return {**out, "reason": exc.reason, "detail": exc.detail}
    except REF.RateDataError as exc:
        return {**out, "reason": "unreadable_price", "detail": str(exc)}
    out["trace"].update(trace)

    # A daily charge inside its free time is genuinely nothing, whatever the
    # card's zeros mean.
    within_free_time = trace.get("days") == 0
    how = C.how_to_verify(kind, list(conditions),
                          billed_rate_is_zero=cents == 0 and not within_free_time)
    if how["method"] != "against_rate":
        reason = {"double_recovery": "included_elsewhere", "at_actuals": "at_actuals",
                  "no_rate": "zero_on_card"}[how["method"]]
        return {**out, "reason": reason, "detail": how["why"]}
    return {**out, "outcome": "priced", "expected": cents / 100}


def _freight(row: dict, m: dict) -> tuple[int, dict]:
    if row.get("breaks"):
        ladder = row["breaks"]
        if any(b.get("flat_amount") is not None for b in ladder):
            raise _Unpriced("basis_not_supported", "a weight table of flat amounts")
        weight = _measure(m, "billed_weight_kg")
        breaks = [REF.Break(_number(b.get("min_kg"), "weight break"),
                            _number(b.get("rate_per_kg"), "rate per kg"))
                  for b in ladder]
        if all(b.rate_per_kg == 0 for b in breaks):
            return 0, {}
        if any(b.rate_per_kg == 0 for b in breaks):
            # The cheapest-break rule would happily choose it.
            raise _Unpriced("zero_on_card", "one weight break is priced at 0")
        try:
            got = REF.expected_freight(weight, breaks,
                                       _number(row.get("minimum_charge") or 0,
                                               "minimum charge"))
        except REF.RateDataError:
            raise
        except ValueError as exc:
            raise _Unpriced("no_price", str(exc)) from exc
        chosen = next(c for c in got["trace"]["candidates"]
                      if c["break_kg"] == got["chosen_break_kg"])
        return REF.to_cents(got["expected_amount"]), {
            "rate": chosen["rate_per_kg"], "quantity": got["chosen_basis_kg"],
            "unit": "billed_weight_kg", "break_kg": got["chosen_break_kg"],
            "minimum_applied": got["minimum_applied"]}
    if row.get("container_rates"):
        cents, used = _containers(row["container_rates"], m, "ocean_freight")
        return cents, {"containers": used}
    if row.get("per_wm") is not None:
        rate = _number(row["per_wm"], "per_wm")
        quantity = _measure(m, "revenue_tons")
        minimum = REF.to_cents(_number(row.get("minimum_charge") or row.get("minimum")
                                       or 0, "minimum"))
        cents = _times(rate, quantity)
        return max(cents, minimum), {"rate": rate, "quantity": quantity,
                                     "unit": "revenue_tons",
                                     "minimum_applied": minimum > cents}
    raise _Unpriced("no_price", "no freight price found on this row")


def price_row(row: dict, measures: dict, surcharges=()) -> dict:
    """Every charge the card prices on this lane: {charge_type: result}.

    A type that appears twice is not resolved by taking one of them.
    """
    conditions = row.get("conditions") or []
    currency = row.get("currency") or row.get("currency_code")
    m = dict(measures)
    if m.get("revenue_tons") is None and m.get("volume_cbm") is not None \
            and m.get("gross_weight_kg") is not None:
        m["revenue_tons"] = REF.revenue_tons(m["volume_cbm"],
                                             m["gross_weight_kg"] / 1000)

    listed = [c for c in row.get("charges") or [] if isinstance(c, dict)]
    out: dict[str, dict] = {}
    if not any(str(c.get("charge_type")).lower() == "freight" for c in listed):
        blank = {"charge_type": "freight", "outcome": "not_priced", "expected": None,
                 "currency": None, "reason": None, "detail": "", "trace": {}}
        try:
            cents, trace = _freight(row, m)
            if cents == 0:
                raise _Unpriced("zero_on_card", "freight is priced at 0")
            out["freight"] = {**blank, "outcome": "priced", "expected": cents / 100,
                              "trace": trace}
            quoted = {p.get("currency") for p in row.get("container_rates") or []
                      if isinstance(p, dict) and p.get("currency")}
            if len(quoted) == 1:
                out["freight"]["currency"] = quoted.pop()
        except _Unpriced as exc:
            out["freight"] = {**blank, "reason": exc.reason, "detail": exc.detail}
        except REF.RateDataError as exc:
            out["freight"] = {**blank, "reason": "unreadable_price", "detail": str(exc)}

    for charge in [*listed, *surcharges]:
        kind = str(charge.get("charge_type")).lower()
        priced = price_charge({**charge, "charge_type": kind}, m, conditions)
        if kind in out:
            priced = {**priced, "outcome": "not_priced", "expected": None,
                      "reason": "listed_twice",
                      "detail": f"{kind} is on the card more than once"}
        out[kind] = priced
    for result in out.values():
        result["currency"] = result["currency"] or currency
    return out
