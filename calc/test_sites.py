"""Drive the site vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import sites as S

V = yaml.safe_load((pathlib.Path(__file__).parent / "site_vectors.yaml")
                   .read_text(encoding="utf-8"))
INDEX = S.load_registry(V["registry"])


@pytest.mark.parametrize("v", V["normalize"], ids=[v["name"] for v in V["normalize"]])
def test_normalize(v):
    assert S.normalize_address(v["address"]) == v["expect"], v["name"]


@pytest.mark.parametrize("v", V["resolve"], ids=[v["name"] for v in V["resolve"]])
def test_resolve(v):
    assert S.resolve_site(v["address"], INDEX) == v["expect"], v["name"]


@pytest.mark.parametrize("v", V["errors"], ids=[v["name"] for v in V["errors"]])
def test_errors(v):
    with pytest.raises(getattr(S, v["raises"])) as exc:
        S.resolve_site(v["address"], INDEX)
    assert v["message"] in str(exc.value), f"{v['name']}: got {exc.value}"


@pytest.mark.parametrize("v", V["errors"], ids=[v["name"] for v in V["errors"]])
def test_describe_reports_rather_than_raises(v):
    out = S.describe(v["address"], INDEX)
    assert out["site_id"] is None
    assert out["outcome"] in ("unknown", "ambiguous")


# --- the registry refuses what it cannot answer with -------------------------

def test_a_site_with_no_aliases_is_refused():
    """It could never be resolved, so it is a silent dead end."""
    with pytest.raises(S.SiteError, match="never be resolved"):
        S.load_registry({"sites": [{"site_id": "x", "aliases": []}]})


def test_a_duplicate_site_id_is_refused():
    with pytest.raises(S.SiteError, match="duplicate site_id"):
        S.load_registry({"sites": [{"site_id": "x", "aliases": ["a"]},
                                   {"site_id": "x", "aliases": ["b"]}]})


def test_a_site_with_no_id_is_refused():
    with pytest.raises(S.SiteError, match="needs a site_id"):
        S.load_registry({"sites": [{"aliases": ["a"]}]})


def test_an_alias_shared_by_two_sites_is_kept_as_ambiguous():
    """Dropping one silently would be the mispricing this module exists to
    prevent; the ambiguity has to reach the point of use."""
    assert sorted(INDEX["shanghai"]) == ["cn_shanghai_01", "cn_shanghai_bonded"]


def test_the_shipped_example_registry_loads_and_resolves():
    index = S.load_registry(pathlib.Path(__file__).parent.parent
                            / "sites" / "example-cn.yaml")
    assert S.resolve_site("Wuxi", index) == "cn_wuxi_01"
    with pytest.raises(S.SiteUnknown):
        S.resolve_site("Shanghai", index)
