"""Reference implementation of the billing calculations.

This is NOT the production path. Production runs as agent flows inside the
Copilot Studio tenant, where we cannot execute tests. This module exists to:

  1. express the pricing rules in an executable, regression-testable form,
  2. predict exactly what the flow expressions should return, so a mismatch
     during in-tenant acceptance is attributable,
  3. guard the rules in CI for free.

It therefore mirrors the flows' INTEGER arithmetic step for step rather than
computing in floats. Power Automate cloud flows have no ceiling() or floor(),
and `div()` on two integers truncates, so every ceiling is built from integer
division. Any divergence between this file and docs/agent-flows.md is a bug in
one of them.

Internal units: grams, cents, cm, cm3, milli-CBM, basis points.
"""
from __future__ import annotations

from dataclasses import dataclass


# --- primitives, exactly as the flows build them -------------------------------

def ceil_div(a: int, b: int) -> int:
    """Ceiling of a/b for positive integers. Flow: div(add(a, sub(b,1)), b)."""
    if b <= 0:
        raise ValueError("divisor must be positive")
    if a < 0:
        raise ValueError("this ceiling is only defined for non-negative values")
    return (a + b - 1) // b


def ceil_to(a: int, inc: int) -> int:
    """Round a up to a multiple of inc. Flow: mul(ceil_div(a, inc), inc)."""
    return ceil_div(a, inc) * inc


def to_milli(value: float) -> int:
    """kg -> g, or any 3-decimal quantity -> integer thousandths.

    Flow: int(formatNumber(mul(value, 1000), 'F0', 'en-US')).
    Inputs must carry at most 2 decimals; see docs/agent-flows.md section 2.
    """
    return int(round(value * 1000))


def to_cents(value: float) -> int:
    """Currency -> integer minor units. Flow: int(formatNumber(mul(v,100),'F0'))."""
    return int(round(value * 100))


class RateDataError(ValueError):
    """A rate figure that must not be computed with until a human has seen it."""


def to_bp(percent: float) -> int:
    """A percentage -> basis points. 24.5% -> 2450."""
    return int(round(percent * 100))


# A per-unit RATE is not an amount. Amounts settle in cents; rates routinely
# carry three or four decimals -- air rates of 3.456 per kg are ordinary.
# Rounding a rate to cents before multiplying it out loses real money: 3.456
# over 1000 kg becomes 3460.00 instead of 3456.00, and the audit reports a
# four-dollar discrepancy that does not exist. So rates are carried in
# ten-thousandths and only the final amount is rounded to cents.
RATE_SCALE = 10_000


def to_rate(value: float) -> int:
    """A per-unit rate -> integer ten-thousandths.

    Refuses more precision than that rather than rounding it away silently,
    because a rate nobody can represent is a figure nobody should compute with.
    """
    scaled = value * RATE_SCALE
    nearest = round(scaled)
    if abs(scaled - nearest) > 1e-6:
        raise RateDataError(
            f"rate {value} carries more than four decimal places. Rounding it "
            "would change the amount it produces, so confirm the intended "
            "precision rather than letting it be guessed."
        )
    return int(nearest)


def require_non_negative(value: float, what: str) -> float:
    """Refuse to compute on a negative input, and say why.

    Negative rates do turn up in real rate cards -- a minus sign picked up from
    a footnote marker, a credit column read as a rate, or a genuine rebate that
    belongs on its own line. None of those should be quietly multiplied out.
    Raising here turns the figure into a clarification on the report instead of
    either a crash or a negative expectation nobody checked.
    """
    if value < 0:
        raise RateDataError(
            f"negative {what}: {value}. Report this for a human to resolve rather "
            "than deriving an expected amount from it: on a rate card a negative "
            "figure is usually a credit column read as a rate, a minus sign picked "
            "up from a footnote marker, or a rebate that belongs on its own line."
        )
    return value


# --- CalcBilledWeight ----------------------------------------------------------

@dataclass(frozen=True)
class Piece:
    actual_kg: float
    l_cm: int
    w_cm: int
    h_cm: int
    count: int = 1

    @property
    def volume_cm3(self) -> int:
        return self.l_cm * self.w_cm * self.h_cm


def volumetric_g(volume_cm3: int, divisor: int) -> int:
    """Volumetric weight in grams. Flow: ceil_div(mul(vol, 1000), divisor)."""
    return ceil_div(volume_cm3 * 1000, divisor)


def billed_weight(
    pieces: list[Piece],
    divisor: int,
    increment_kg: float,
    aggregation: str = "per_piece",
) -> dict:
    """Chargeable and billed weight.

    `chargeable_kg` is a property of the shipment. `billed_kg` is what the
    carrier charges on, after rounding up to the billing increment. They are
    different quantities and a weight-break upgrade (CalcExpectedFreight) can
    push the charged basis above both -- see references/weight-rules.md.
    """
    if aggregation not in ("per_piece", "shipment_total"):
        raise ValueError(f"unknown aggregation: {aggregation}")
    inc_g = to_milli(increment_kg)
    if inc_g <= 0:
        raise ValueError("increment must be positive")
    if divisor <= 0:
        raise ValueError("divisor must be positive")
    for p in pieces:
        require_non_negative(p.actual_kg, "actual weight")
        for dim, label in ((p.l_cm, "length"), (p.w_cm, "width"), (p.h_cm, "height")):
            require_non_negative(dim, f"{label} in cm")

    per_piece = []
    for p in pieces:
        a_g = to_milli(p.actual_kg)
        v_g = volumetric_g(p.volume_cm3, divisor)
        per_piece.append({
            "count": p.count,
            "actual_g": a_g,
            "volumetric_g": v_g,
            "chargeable_g": max(a_g, v_g),
        })

    if aggregation == "per_piece":
        chargeable_g = sum(r["chargeable_g"] * r["count"] for r in per_piece)
    else:
        total_actual_g = sum(to_milli(p.actual_kg) * p.count for p in pieces)
        total_volume_cm3 = sum(p.volume_cm3 * p.count for p in pieces)
        chargeable_g = max(total_actual_g, volumetric_g(total_volume_cm3, divisor))

    return {
        "chargeable_kg": chargeable_g / 1000,
        "billed_kg": ceil_to(chargeable_g, inc_g) / 1000,
        "trace": {
            "divisor": divisor,
            "increment_kg": increment_kg,
            "aggregation": aggregation,
            "chargeable_g": chargeable_g,
            "per_piece": per_piece,
        },
    }


def compare_aggregations(pieces: list[Piece], divisor: int,
                         increment_kg: float, tolerance_kg: float = 0.01) -> dict:
    """Both aggregation conventions, and whether they disagree on this shipment.

    `per_piece` is always >= `shipment_total`, because summing the greater of
    each pair is never less than the greater of the two sums. So the choice is
    not neutral: defaulting to per_piece overstates the expectation and MISSES
    real overcharges, while defaulting to shipment_total understates it and
    INVENTS them.

    On a uniform shipment the two are identical and nothing needs deciding. They
    only diverge on mixed density -- a heavy piece beside a light bulky one --
    and there the gap can be 50% or more. So the useful behaviour is not to pick
    one, it is to pick the contract's convention where there is one and raise a
    clarification where the two disagree materially and the contract is silent.
    This is what references/weight-rules.md section 3 asks for.
    """
    per_piece = billed_weight(pieces, divisor, increment_kg, "per_piece")
    shipment = billed_weight(pieces, divisor, increment_kg, "shipment_total")
    diverges = (to_milli(per_piece["billed_kg"]) - to_milli(shipment["billed_kg"])
                > to_milli(tolerance_kg))
    return {
        "per_piece_kg": per_piece["billed_kg"],
        "shipment_total_kg": shipment["billed_kg"],
        "difference_kg": round(per_piece["billed_kg"] - shipment["billed_kg"], 3),
        "diverges": diverges,
        "guidance": (
            "the two conventions disagree on this shipment; take the convention "
            "from the contract, and report a clarification with both figures if "
            "it is silent"
            if diverges else
            "both conventions agree, so the convention does not matter here"
        ),
    }


# --- CalcExpectedFreight -------------------------------------------------------

@dataclass(frozen=True)
class Break:
    min_kg: float
    rate_per_kg: float


def expected_freight(
    billed_kg: float,
    breaks: list[Break],
    minimum_charge: float = 0.0,
) -> dict:
    """Cheapest legitimate freight charge.

    Both candidate families are required. Charging at the shipment's own weight
    is the ordinary case; rounding up to a higher break is legitimate when the
    total is lower, and flagging it is the false positive that c10 caught.
    """
    if not breaks:
        raise ValueError("at least one break is required")
    require_non_negative(billed_kg, "billed weight")
    require_non_negative(minimum_charge, "minimum charge")
    for b in breaks:
        require_non_negative(b.rate_per_kg, f"rate at the {b.min_kg} kg break")
        require_non_negative(b.min_kg, "weight break")
    billed_g = to_milli(billed_kg)
    ladder = sorted(breaks, key=lambda b: b.min_kg)

    candidates = []

    own = [b for b in ladder if to_milli(b.min_kg) <= billed_g]
    if own:
        b = own[-1]
        candidates.append({
            "basis_kg": billed_kg,
            "break_kg": b.min_kg,
            "rate_per_kg": b.rate_per_kg,
            "amount_cents": ceil_div(billed_g * to_rate(b.rate_per_kg), 100_000),
            "kind": "own_weight",
        })

    for b in ladder:
        b_g = to_milli(b.min_kg)
        if b_g > billed_g:
            candidates.append({
                "basis_kg": b.min_kg,
                "break_kg": b.min_kg,
                "rate_per_kg": b.rate_per_kg,
                "amount_cents": ceil_div(b_g * to_rate(b.rate_per_kg), 100_000),
                "kind": "break_upgrade",
            })

    if not candidates:
        raise ValueError("no applicable break for this weight")

    best = min(candidates, key=lambda c: c["amount_cents"])
    amount_cents = max(best["amount_cents"], to_cents(minimum_charge))
    return {
        "expected_amount": amount_cents / 100,
        "chosen_break_kg": best["break_kg"],
        "chosen_basis_kg": best["basis_kg"],
        "minimum_applied": amount_cents != best["amount_cents"],
        "trace": {"candidates": candidates},
    }


# --- CalcExpectedSurcharge -----------------------------------------------------

BASES = (
    "per_kg", "percent", "per_teu", "per_container", "per_cbm", "per_revenue_ton",
)


def expected_surcharge(basis: str, rate: float, **measures) -> dict:
    """Expected surcharge on the stated basis.

    There is deliberately no default basis. Defaulting to `percent` is exactly
    the sea-BAF error this whole design exists to prevent, so a missing or
    unknown basis raises and the skill turns it into a clarification request.
    """
    if not basis:
        raise ValueError("basis_required")
    if basis not in BASES:
        raise ValueError(f"unknown_basis: {basis}")
    require_non_negative(rate, f"{basis} rate")

    def need(name: str):
        v = measures.get(name)
        if v is None:
            raise ValueError(f"missing_measure: {name} is required for basis {basis}")
        return v

    if basis == "per_kg":
        cents = ceil_div(to_milli(need("weight_kg")) * to_rate(rate), 100_000)
    elif basis == "percent":
        cents = ceil_div(to_cents(need("base_amount")) * to_bp(rate), 10000)
    elif basis == "per_teu":
        cents = ceil_div(int(need("teu")) * to_rate(rate), 100)
    elif basis == "per_container":
        cents = ceil_div(int(need("container_count")) * to_rate(rate), 100)
    elif basis == "per_cbm":
        cents = ceil_div(to_milli(need("cbm")) * to_rate(rate), 100_000)
    else:  # per_revenue_ton
        cents = ceil_div(to_milli(need("revenue_tons")) * to_rate(rate), 100_000)

    return {
        "expected_amount": cents / 100,
        "trace": {"basis": basis, "rate": rate,
                  "measures": {k: v for k, v in measures.items() if v is not None}},
    }


def revenue_tons(cbm: float, weight_tonnes: float) -> float:
    """W/M basis: the greater of measurement and weight. See sea-module.md."""
    return max(to_milli(cbm), to_milli(weight_tonnes)) / 1000


# --- CompareAmount -------------------------------------------------------------

def compare_amount(
    billed: float,
    expected: float,
    tolerance_abs: float = 0.01,
    tolerance_pct: float = 0.0,
) -> dict:
    """Numeric comparison only. The flow returns no verdict symbol."""
    b, e = to_cents(billed), to_cents(expected)
    tol = max(to_cents(tolerance_abs), ceil_div(abs(e) * to_bp(tolerance_pct), 10000))
    diff = b - e
    if abs(diff) <= tol:
        verdict = "match"
    else:
        verdict = "over" if diff > 0 else "under"
    return {
        "verdict": verdict,
        "variance": diff / 100,
        "trace": {"tolerance_cents": tol, "billed_cents": b, "expected_cents": e},
    }


def compare_weight(billed_kg: float, expected_kg: float,
                   tolerance_kg: float = 0.01) -> dict:
    """Weight comparison. Tolerance is floating-point noise only.

    Not 0.5 kg: that was a proxy for unmodelled rounding and it failed both
    ways, hiding a real 0.4 kg overcharge while firing on a legal round-up.
    Rounding is modelled in billed_weight, so the expectation is exact.
    """
    b, e = to_milli(billed_kg), to_milli(expected_kg)
    tol = to_milli(tolerance_kg)
    diff = b - e
    if abs(diff) <= tol:
        verdict = "match"
    else:
        verdict = "over" if diff > 0 else "under"
    return {"verdict": verdict, "variance_kg": diff / 1000}
