"""Drive the resolution vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import resolution as R

V = yaml.safe_load((pathlib.Path(__file__).parent / "resolution_vectors.yaml").read_text(encoding="utf-8"))
ROWS = [R.RateRow(**r) for r in V["rows"]]
CARRIER_ALIASES = V["aliases"]["carrier"]
ENTITY_ALIASES = V["aliases"]["entity"]


def ids(group: str):
    return [v["name"] for v in V[group]]


def mkquery(d: dict) -> R.Query:
    return R.Query(
        carrier_as_billed=d.get("carrier_as_billed", ""),
        entity_as_billed=d.get("entity_as_billed", ""),
        service=d["service"],
        lane_key=d["lane_key"],
        currency=d["currency"],
        shipment_date=d["shipment_date"],
        domain=d.get("domain", "logistics"),
        origin_site_id=d.get("origin_site_id"),
        quote_ref=d.get("quote_ref"),
        charge_type=d.get("charge_type", "freight"),
        carrier_id=d.get("carrier_id"),
        entity_id=d.get("entity_id"),
    )


@pytest.mark.parametrize("v", V["resolve_carrier"], ids=ids("resolve_carrier"))
def test_resolve_carrier(v):
    q = R.Query(
        carrier_as_billed=v["carrier_as_billed"],
        entity_as_billed=v["entity_as_billed"],
        service="EXPRESS", lane_key="x", currency="USD", shipment_date="2026-11-05",
    )
    out = R.resolve_carrier(q, CARRIER_ALIASES, ENTITY_ALIASES)
    exp = v["expect"]
    assert out["outcome"] == exp["outcome"], v["name"]
    for key in ("carrier_id", "entity_id"):
        if key in exp:
            assert out[key] == exp[key], f"{v['name']}: {key}"
    if "missing" in exp:
        assert out["missing"] == exp["missing"], v["name"]


@pytest.mark.parametrize("v", V["resolve_rate"], ids=ids("resolve_rate"))
def test_resolve_rate(v):
    out = R.resolve_rate(mkquery(v["query"]), ROWS)
    exp = v["expect"]
    assert out["outcome"] == exp["outcome"], f"{v['name']}: {out}"

    if "rate_card_id" in exp:
        assert out["rate"] is not None, v["name"]
        assert out["rate"].rate_card_id == exp["rate_card_id"], v["name"]
    if "candidates" in exp:
        assert out["candidates"] == exp["candidates"], v["name"]
    if "gap_reason" in exp:
        assert out["gap"]["reason"] == exp["gap_reason"], v["name"]
    if "relaxed_dimension" in exp:
        assert out["gap"]["relaxed_dimension"] == exp["relaxed_dimension"], v["name"]
    if "precedence_layer" in exp:
        assert out["trace"]["precedence_layer"] == exp["precedence_layer"], v["name"]
    if "pinned_by_quote" in exp:
        assert out["trace"]["pinned_by_quote"] == exp["pinned_by_quote"], v["name"]

    # A resolved outcome must never carry a gap, and an unresolved one must
    # always carry one -- otherwise an invoice can fall through silently.
    if out["outcome"] == "resolved":
        assert out["gap"] is None and out["rate"] is not None
    else:
        assert out["gap"] is not None and out["rate"] is None


@pytest.mark.parametrize("v", V["gap_key_stability"], ids=ids("gap_key_stability"))
def test_gap_key_stability(v):
    ka = R.gap_key(v["reason"], mkquery(v["a"]))
    kb = R.gap_key(v.get("reason_b", v["reason"]), mkquery(v["b"]))
    if v["same"]:
        assert ka == kb, f"{v['name']}: keys should match"
    else:
        assert ka != kb, f"{v['name']}: keys should differ"


@pytest.mark.parametrize("v", V["routing"], ids=[r["reason"] for r in V["routing"]])
def test_routing(v):
    out = R.route(v["reason"])
    assert out["owner"] == v["owner"]
    assert out["sla_business_days"] == v["sla_business_days"]


# --- invariants ---------------------------------------------------------------

def test_every_gap_reason_has_an_owner():
    """A gap nobody owns is a gap nobody closes."""
    unrouted = [r for r in R.GAP_REASONS if r not in R.OWNERS]
    assert unrouted == [], f"gap reasons with no owner: {unrouted}"


def test_resolution_never_tie_breaks():
    """Two rows in the top layer must stay ambiguous however they are ordered."""
    q = mkquery({"carrier_id": "sf_express", "entity_id": "acme_hk",
                 "service": "EXPRESS", "lane_key": "CN-US-W", "currency": "USD",
                 "shipment_date": "2026-11-03"})
    forward = R.resolve_rate(q, ROWS)
    reverse = R.resolve_rate(q, list(reversed(ROWS)))
    assert forward["outcome"] == reverse["outcome"] == "ambiguous"
    assert forward["candidates"] == reverse["candidates"]


def test_gap_key_is_deterministic_across_calls():
    q = mkquery({"carrier_id": "dhl_express", "entity_id": "acme_hk",
                 "service": "EXPRESS", "lane_key": "CN5-US2", "currency": "USD",
                 "shipment_date": "2026-12-03"})
    assert R.gap_key("no_rate_for_date", q) == R.gap_key("no_rate_for_date", q)


def test_unknown_gap_reason_is_rejected():
    q = mkquery({"carrier_id": "x", "entity_id": "y", "service": "EXPRESS",
                 "lane_key": "l", "currency": "USD", "shipment_date": "2026-01-01"})
    with pytest.raises(ValueError):
        R.gap_key("looks_wrong_to_me", q)


def test_unreferenced_spot_quote_is_never_applied_silently():
    """A spot quote is per shipment. Without its reference, resolution asks."""
    q = mkquery({"carrier_id": "meridian", "entity_id": "acme_eu", "service": "FCL",
                 "lane_key": "CNSHA-NLRTM", "currency": "USD",
                 "shipment_date": "2026-02-12"})
    out = R.resolve_rate(q, ROWS)
    assert out["outcome"] == "ambiguous"
    assert "rc-spot-shanghai-rtm" in out["trace"]["unreferenced_quotes"]

    # With the reference present it resolves straight to that quote.
    pinned = R.resolve_rate(
        mkquery({**{"carrier_id": "meridian", "entity_id": "acme_eu", "service": "FCL",
                    "lane_key": "CNSHA-NLRTM", "currency": "USD",
                    "shipment_date": "2026-02-12"},
                 "quote_ref": "ML-Q-26-0881"}),
        ROWS,
    )
    assert pinned["outcome"] == "resolved"
    assert pinned["rate"].rate_card_id == "rc-spot-shanghai-rtm"
