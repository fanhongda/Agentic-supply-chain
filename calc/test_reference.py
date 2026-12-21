"""Drive the shared vectors against the reference implementation.

Every vector in calc/vectors.yaml is a row of the contract the agent flows must
also satisfy. Run: python3 -m pytest calc/ -q
"""
from __future__ import annotations

import pathlib

import pytest
import yaml

import reference as r

VECTORS = yaml.safe_load((pathlib.Path(__file__).parent / "vectors.yaml").read_text(encoding="utf-8"))


def ids(group: str):
    return [v["name"] for v in VECTORS[group]]


def check(actual: dict, expect: dict, name: str):
    for key, want in expect.items():
        assert key in actual, f"{name}: result has no '{key}'"
        got = actual[key]
        if isinstance(want, float) or isinstance(got, float):
            assert got == pytest.approx(want, abs=1e-9), f"{name}: {key} {got} != {want}"
        else:
            assert got == want, f"{name}: {key} {got!r} != {want!r}"


@pytest.mark.parametrize("v", VECTORS["billed_weight"], ids=ids("billed_weight"))
def test_billed_weight(v):
    pieces = [r.Piece(**p) for p in v["pieces"]]
    out = r.billed_weight(
        pieces, v["divisor"], v["increment_kg"], v.get("aggregation", "per_piece")
    )
    check(out, v["expect"], v["name"])


@pytest.mark.parametrize("v", VECTORS["expected_freight"], ids=ids("expected_freight"))
def test_expected_freight(v):
    out = r.expected_freight(
        v["billed_kg"],
        [r.Break(**b) for b in v["breaks"]],
        v.get("minimum_charge", 0.0),
    )
    check(out, v["expect"], v["name"])


@pytest.mark.parametrize("v", VECTORS["expected_surcharge"], ids=ids("expected_surcharge"))
def test_expected_surcharge(v):
    out = r.expected_surcharge(v["basis"], v["rate"], **v["measures"])
    check(out, v["expect"], v["name"])


@pytest.mark.parametrize("v", VECTORS["revenue_tons"], ids=ids("revenue_tons"))
def test_revenue_tons(v):
    assert r.revenue_tons(v["cbm"], v["weight_tonnes"]) == pytest.approx(v["expect"])


@pytest.mark.parametrize("v", VECTORS["surcharge_errors"], ids=ids("surcharge_errors"))
def test_surcharge_errors(v):
    with pytest.raises(ValueError) as exc:
        r.expected_surcharge(v["basis"], v["rate"], **v["measures"])
    assert v["raises"] in str(exc.value)


@pytest.mark.parametrize("v", VECTORS["compare_amount"], ids=ids("compare_amount"))
def test_compare_amount(v):
    check(r.compare_amount(v["billed"], v["expected"]), v["expect"], v["name"])


@pytest.mark.parametrize("v", VECTORS["compare_weight"], ids=ids("compare_weight"))
def test_compare_weight(v):
    check(r.compare_weight(v["billed_kg"], v["expected_kg"]), v["expect"], v["name"])


# --- properties the flow expressions must also hold ---------------------------

@pytest.mark.parametrize("inc_g", [500, 1000, 100])
@pytest.mark.parametrize("value_g", [0, 1, 99, 100, 499, 500, 501, 52250, 140000])
def test_ceil_to_is_idempotent_and_never_overshoots(value_g, inc_g):
    """ceil_to must not add an increment to a value already on the boundary.

    This is the exact failure mode of the community "subtract 0.1 then add 1"
    workaround, and it is what would silently inflate every clean invoice.
    """
    out = r.ceil_to(value_g, inc_g)
    assert out >= value_g
    assert out - value_g < inc_g
    assert out % inc_g == 0
    assert r.ceil_to(out, inc_g) == out


def test_break_upgrade_never_costs_more_than_own_weight():
    """expected_freight is a minimum, so adding breaks can only lower it."""
    base = r.expected_freight(95.0, [r.Break(45, 4.20)])["expected_amount"]
    with_upgrade = r.expected_freight(
        95.0, [r.Break(45, 4.20), r.Break(100, 3.50)]
    )["expected_amount"]
    assert with_upgrade <= base


def test_percent_basis_and_per_teu_disagree_on_the_same_shipment():
    """The sea-BAF error in one assertion: the bases are not interchangeable."""
    per_teu = r.expected_surcharge("per_teu", 120.00, teu=4)["expected_amount"]
    as_pct = r.expected_surcharge("percent", 15.0, base_amount=4800.00)["expected_amount"]
    assert per_teu == 480.00 and as_pct == 720.00


@pytest.mark.parametrize("v", VECTORS["refusals"], ids=ids("refusals"))
def test_refusals(v):
    """Figures a human must see before anything is computed from them."""
    kind = v["kind"]

    if kind == "freight_ok":
        out = r.expected_freight(v["billed_kg"], [r.Break(**b) for b in v["breaks"]])
        assert out["expected_amount"] == pytest.approx(v["expect"]), v["name"]
        return

    with pytest.raises(r.RateDataError) as exc:
        if kind == "freight":
            r.expected_freight(v["billed_kg"], [r.Break(**b) for b in v["breaks"]],
                               v.get("minimum_charge", 0.0))
        elif kind == "surcharge":
            r.expected_surcharge(v["basis"], v["rate"], **v["measures"])
        elif kind == "weight":
            r.billed_weight([r.Piece(**p) for p in v["pieces"]],
                            v["divisor"], v["increment_kg"])
        else:
            raise AssertionError(f"unknown refusal kind: {kind}")
    assert v["raises"] in str(exc.value), f"{v['name']}: {exc.value}"


def test_a_refusal_is_distinguishable_from_a_programming_error():
    """The auditor turns RateDataError into a clarification, so it must not be
    confused with a generic ValueError from a bad call."""
    assert issubclass(r.RateDataError, ValueError)
    with pytest.raises(r.RateDataError):
        r.expected_surcharge("per_teu", -1.0, teu=1)
    # A missing measure is a different failure and stays a plain ValueError.
    with pytest.raises(ValueError) as exc:
        r.expected_surcharge("per_teu", 1.0)
    assert not isinstance(exc.value, r.RateDataError)


@pytest.mark.parametrize("v", VECTORS["aggregation_divergence"],
                         ids=ids("aggregation_divergence"))
def test_aggregation_divergence(v):
    out = r.compare_aggregations([r.Piece(**p) for p in v["pieces"]],
                                 v["divisor"], v["increment_kg"])
    check(out, v["expect"], v["name"])
    assert out["guidance"], "a divergence verdict must explain itself"


def test_per_piece_is_never_lighter_than_shipment_total():
    """Summing the greater of each pair is never less than the greater of the
    two sums. The default is therefore not neutral: it decides whether the tool
    misses overcharges or invents them."""
    cases = [
        [r.Piece(10.0, 30, 20, 20), r.Piece(2.0, 50, 40, 30)],
        [r.Piece(1.0, 10, 10, 10), r.Piece(100.0, 10, 10, 10)],
        [r.Piece(5.0, 60, 50, 40)],
        [r.Piece(3.0, 20, 20, 20) for _ in range(7)],
    ]
    for pieces in cases:
        out = r.compare_aggregations(pieces, 6000, 0.5)
        assert out["per_piece_kg"] >= out["shipment_total_kg"]
        assert out["difference_kg"] >= 0


@pytest.mark.parametrize("v", VECTORS["rate_precision"], ids=ids("rate_precision"))
def test_rate_precision(v):
    """A rate rounded to cents before multiplying loses real money."""
    if "surcharge" in v:
        s = v["surcharge"]
        got = r.expected_surcharge(s["basis"], s["rate"], **s["measures"])
    else:
        got = r.expected_freight(v["billed_kg"], [r.Break(**b) for b in v["breaks"]])
    assert got["expected_amount"] == pytest.approx(v["expect"], abs=1e-9), v["name"]


def test_a_rate_is_not_rounded_to_cents_before_multiplying():
    """The bug this guards: 3.456 over 1000 kg became 3460.00 instead of
    3456.00, a four-dollar discrepancy reported against a correct invoice."""
    exact = 3.456 * 1000
    got = r.expected_freight(1000.0, [r.Break(0, 3.456)])["expected_amount"]
    assert got == pytest.approx(exact, abs=0.005)


def test_amounts_still_settle_in_cents():
    """Rates carry four decimals; the amount they produce does not."""
    got = r.expected_freight(3.0, [r.Break(0, 1.0001)])["expected_amount"]
    assert got == round(got, 2)
