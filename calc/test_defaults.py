"""Tests for the industry-default layer.

The value of this layer is not the numbers, it is that a defaulted value never
looks like a contractual one. A dispute letter resting on "the industry
convention is 6000" is a weaker position than one quoting the annex, and the
report must not blur the two.
"""
from __future__ import annotations

import pytest

import defaults as D


def test_a_stated_value_always_wins():
    """Rank 1 of the precedence ladder. A default never overrides a contract."""
    r = D.resolve_parameter("AIR", "divisor", stated_value=5000)
    assert r["value"] == 5000
    assert r["source"] == "contract"


def test_air_takes_the_iata_divisor_when_the_contract_is_silent():
    r = D.resolve_parameter("AIR", "divisor")
    assert r["value"] == 6000
    assert r["source"] == "default"
    assert not D.blocks_approval("AIR", "divisor")


def test_air_rounding_and_aggregation_are_defaulted_too():
    assert D.resolve_parameter("AIR", "increment_kg")["value"] == 0.5
    # per_piece, not shipment_total: multi-piece and palletised air shipments
    # are rated piece by piece and summed. per_piece is always the greater of
    # the two, so this default risks missing a real overcharge rather than
    # inventing one -- the safer failure for a tool people have to trust.
    assert D.resolve_parameter("AIR", "aggregation")["value"] == "per_piece"


def test_aggregation_is_marked_lower_confidence_than_the_divisor():
    """The divisor is a published standard; the aggregation convention is not
    as firm, and mixed-density shipments can differ by 10% or more."""
    assert D.resolve_parameter("AIR", "divisor")["confidence"] == "high"
    assert D.resolve_parameter("AIR", "aggregation")["confidence"] == "medium"


# --- the boundary that matters ------------------------------------------------

@pytest.mark.parametrize("parameter", ["divisor", "increment_kg", "aggregation"])
def test_express_never_takes_a_default(parameter):
    """Express divisors are carrier-specific: 5000 for DHL/FedEx/UPS, 6000 for
    most SF products. Defaulting to either misprices the other, and a larger
    divisor understates chargeable weight -- so the audit would expect less
    than the carrier correctly billed and report an overcharge that is not
    there. This is the c04 failure, manufactured at scale."""
    r = D.resolve_parameter("EXPRESS", parameter)
    assert r["value"] is None
    assert r["source"] == "missing"
    assert D.blocks_approval("EXPRESS", parameter)
    assert "carrier-specific" in r["why"]


def test_a_stated_express_divisor_is_still_honoured():
    r = D.resolve_parameter("EXPRESS", "divisor", stated_value=5000)
    assert r["value"] == 5000 and r["source"] == "contract"


def test_an_unknown_service_gets_no_default():
    assert D.resolve_parameter("BARGE", "divisor")["source"] == "missing"


def test_sea_fcl_has_no_divisor_to_default():
    assert D.blocks_approval("FCL", "divisor")


# --- provenance in the report -------------------------------------------------

def test_a_default_reads_as_a_default():
    text = D.describe(D.resolve_parameter("AIR", "divisor"), "divisor")
    assert "6000" in text
    assert "industry default" in text
    assert "not stated in contract" in text


def test_a_contractual_value_reads_as_contractual():
    text = D.describe(D.resolve_parameter("AIR", "divisor", 5000), "divisor")
    assert "per contract" in text
    assert "default" not in text


def test_the_two_descriptions_are_never_confusable():
    defaulted = D.describe(D.resolve_parameter("AIR", "divisor"), "divisor")
    contractual = D.describe(D.resolve_parameter("AIR", "divisor", 6000), "divisor")
    assert defaulted != contractual, (
        "the same number from two sources must not render identically"
    )


# --- the config itself --------------------------------------------------------

def test_every_default_explains_itself():
    cfg = D.load()
    for service, params in (cfg.get("defaults") or {}).items():
        for name, entry in params.items():
            if name == "note":
                continue
            assert entry.get("why", "").strip(), f"{service}.{name} has no reason"
            assert entry.get("confidence") in ("high", "medium", "low"), \
                f"{service}.{name} has no confidence"


def test_never_default_services_say_why():
    cfg = D.load()
    for service, entry in (cfg.get("never_default") or {}).items():
        assert entry.get("why", "").strip(), f"{service} refuses defaults with no reason"
        assert entry.get("parameters"), f"{service} names no parameters"


def test_no_service_both_defaults_and_refuses_a_parameter():
    cfg = D.load()
    for service, entry in (cfg.get("never_default") or {}).items():
        defaulted = set((cfg.get("defaults") or {}).get(service, {})) - {"note"}
        overlap = defaulted & set(entry.get("parameters") or [])
        assert not overlap, f"{service} both defaults and refuses: {sorted(overlap)}"
