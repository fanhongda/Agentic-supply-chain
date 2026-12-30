"""Drive the pricing vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import pricing as P

V = yaml.safe_load((pathlib.Path(__file__).parent / "pricing_vectors.yaml")
                   .read_text(encoding="utf-8"))


def _check(got, v):
    if "expect" in v:
        assert (got["outcome"], got["expected"]) == ("priced", v["expect"]), got
    else:
        assert (got["outcome"], got["reason"]) == ("not_priced", v["reason"]), got
        assert got["expected"] is None


@pytest.mark.parametrize("v", V["charges"], ids=[v["name"] for v in V["charges"]])
def test_price_charge(v):
    _check(P.price_charge(v["charge"], v["measures"], v.get("conditions", ())), v)


@pytest.mark.parametrize("v", V["freight"], ids=[v["name"] for v in V["freight"]])
def test_price_freight(v):
    _check(P.price_row(v["row"], v["measures"])["freight"], v)


def test_a_charge_listed_twice_is_not_resolved_by_taking_one():
    twice = [{"charge_type": "x", "basis": "per_shipment", "value": n} for n in (5, 9)]
    got = P.price_row({"charges": twice}, {})["x"]
    assert got["expected"] is None and got["reason"] == "listed_twice"


def test_a_surcharge_from_another_row_is_priced_with_the_lane():
    got = P.price_row({"currency": "EUR"}, {"billed_weight_kg": 50},
                      [{"charge_type": "PSS", "basis": "per_kg", "value": 0.1}])
    assert got["pss"]["expected"] == 5.0 and got["pss"]["currency"] == "EUR"
