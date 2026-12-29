"""Drive the shipment vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import shipment as S
import sites as SITES

V = yaml.safe_load((pathlib.Path(__file__).parent / "shipment_vectors.yaml")
                   .read_text(encoding="utf-8"))
P = S.load_precedence()


def facts_of(rows):
    return [S.Fact(field=r[0], value=r[1], document=r[2],
                   source_line=r[3] if len(r) > 3 else "") for r in rows]


@pytest.mark.parametrize("v", V["reconcile"], ids=[v["name"] for v in V["reconcile"]])
def test_reconcile(v):
    out = S.reconcile(v["field"], facts_of(v["facts"]), P)
    exp = v["expect"]
    assert out["outcome"] == exp["outcome"], f"{v['name']}: {out}"
    assert out["value"] == exp["value"], v["name"]
    got_source = out["source"]["document"] if out["source"] else None
    assert got_source == exp["source"], v["name"]
    assert sorted(f["kind"] for f in out["findings"]) == sorted(v["findings"]), \
        f"{v['name']}: {out['findings']}"


@pytest.mark.parametrize("v", V["reconcile"], ids=[v["name"] for v in V["reconcile"]])
def test_every_finding_cites_its_documents(v):
    """A number with no provenance cannot be argued with a forwarder."""
    out = S.reconcile(v["field"], facts_of(v["facts"]), P)
    for finding in out["findings"]:
        assert finding["field"] == v["field"]
        assert finding["detail"]


@pytest.mark.parametrize("v", V["precedence_table"],
                         ids=[v["name"] for v in V["precedence_table"]])
def test_precedence_table_refusals(v):
    with pytest.raises(S.ShipmentError) as exc:
        S.load_precedence(v["table"])
    assert v["message"] in str(exc.value), f"{v['name']}: got {exc.value}"


def test_an_unknown_document_type_is_refused():
    row = V["errors"][0]["fact"]
    with pytest.raises(S.ShipmentError, match=V["errors"][0]["message"]):
        _ = S.Fact(row[0], row[1], row[2], row[3]).role


def test_a_field_with_no_rule_is_refused():
    v = V["errors"][1]
    with pytest.raises(S.ShipmentError, match=v["message"]):
        S.reconcile(v["field"], facts_of(v["facts"]), P)


# --- the shipped table ---------------------------------------------------------

def test_no_ladder_in_the_shipped_table_admits_the_audited_bill():
    for field, spec in P.items():
        for role in spec.get("ladder") or []:
            assert role not in S.NEVER_AUTHORITATIVE, field


def test_chargeable_weight_takes_no_shipper_declaration():
    """It is derived, and recomputing it IS the audit. A shipper's figure
    would be checking our own arithmetic against our own arithmetic."""
    assert P["chargeable_weight_kg"]["ladder"] == ["carrier_measurement"]


def test_reconcile_all_covers_every_field_in_the_table():
    out = S.reconcile_all([], P)
    assert set(out) == set(P)
    assert all(o["outcome"] == "absent" for o in out.values())


# --- origin site -----------------------------------------------------------------

SITE_INDEX = SITES.load_registry(yaml.safe_load(
    (pathlib.Path(__file__).parent / "site_vectors.yaml").read_text(encoding="utf-8"))["registry"])


@pytest.mark.parametrize("v", V["origin_site"], ids=[v["name"] for v in V["origin_site"]])
def test_origin_site(v):
    out = S.origin_site(facts_of(v["facts"]), SITE_INDEX)
    exp = v["expect"]
    assert out["outcome"] == exp["outcome"], out
    assert out["site_id"] == exp["site_id"]
    assert (out["source"] or {}).get("document") == exp["source"]
    assert sorted(f["kind"] for f in out["findings"]) == sorted(v["findings"]), out


def test_origin_rule_refuses_the_audited_bill():
    with pytest.raises(S.ShipmentError, match="evidence about itself"):
        S.load_origin_rule({"origin_site": {"field": "pickup_address", "ladder": ["claim"]}})
