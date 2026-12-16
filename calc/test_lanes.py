"""Drive the lane vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import lanes as L

V = yaml.safe_load((pathlib.Path(__file__).parent / "lane_vectors.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("v", V["normalize"], ids=[v["name"] for v in V["normalize"]])
def test_normalize(v):
    got = L.normalize_lane(v["lane_type"], v["origin"], v["dest"], v.get("carrier_id"))
    assert got == v["expect"], v["name"]


@pytest.mark.parametrize("v", V["errors"], ids=[v["name"] for v in V["errors"]])
def test_errors(v):
    with pytest.raises(L.LaneError) as exc:
        L.normalize_lane(v["lane_type"], v["origin"], v["dest"], v.get("carrier_id"))
    assert v["raises"] in str(exc.value), f"{v['name']}: got {exc.value}"


@pytest.mark.parametrize("v", V["roundtrip"], ids=[v["lane_key"] for v in V["roundtrip"]])
def test_roundtrip(v):
    parts = L.parse_lane_key(v["lane_key"])
    for key in ("lane_type", "origin", "destination"):
        assert parts[key] == v[key], f"{v['lane_key']}: {key}"
    if v.get("carrier_id"):
        assert parts["carrier_id"] == v["carrier_id"]


@pytest.mark.parametrize("v", V["directional"], ids=[v["lane_key"] for v in V["directional"]])
def test_directional(v):
    assert L.reverse_lane(v["lane_key"]) == v["reversed"]
    assert v["lane_key"] != v["reversed"], "a lane must not equal its own reverse"
    assert L.reverse_lane(v["reversed"]) == v["lane_key"]


def test_normalization_is_idempotent():
    """Normalizing an already-canonical key's parts returns the same key."""
    for v in V["roundtrip"]:
        parts = L.parse_lane_key(v["lane_key"])
        if parts["lane_type"] == "global":
            continue
        again = L.normalize_lane(
            parts["lane_type"], parts["origin"], parts["destination"], parts["carrier_id"]
        )
        assert again == v["lane_key"]


def test_two_spellings_of_one_lane_converge():
    """The whole point: contract side and invoice side must agree."""
    from_contract = L.normalize_lane("port_pair", "CNSHA", "NLRTM")
    from_invoice = L.normalize_lane("port_pair", " cnsha", "nlrtm ")
    assert from_contract == from_invoice
