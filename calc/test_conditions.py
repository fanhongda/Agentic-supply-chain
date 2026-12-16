"""Drive the condition vectors against the reference implementation.

Note the explicit encoding on read_text. Without it Python uses the platform
default, which on Windows is cp1252, and these vectors carry the Chinese remark
text they were written from -- so the suite fails to collect on a Windows
machine while passing on Linux. Every file read in this repository names its
encoding for that reason.
"""
from __future__ import annotations

import pathlib

import pytest
import yaml

import conditions as C

V = yaml.safe_load((pathlib.Path(__file__).parent / "condition_vectors.yaml").read_text(encoding="utf-8"))


def ids(group):
    return [v["name"] for v in V[group]]


@pytest.mark.parametrize("v", V["evaluate"], ids=ids("evaluate"))
def test_evaluate(v):
    out = C.evaluate_conditions(v["conditions"], v["facts"])
    for key, want in v["expect"].items():
        assert out[key] == want, f"{v['name']}: {key} = {out[key]!r}, want {want!r}"


@pytest.mark.parametrize("v", V["scope"], ids=ids("scope"))
def test_scope(v):
    got = C.charge_is_double_recovery(v["charge"], v["conditions"])
    assert got == str(v["expect"]), f"{v['name']}: {got}"


@pytest.mark.parametrize("v", V["errors"], ids=ids("errors"))
def test_errors(v):
    with pytest.raises(C.ConditionError) as exc:
        C.evaluate_conditions(v["conditions"], v["facts"])
    assert v["raises"] in str(exc.value), f"{v['name']}: {exc.value}"


# --- invariants ---------------------------------------------------------------

def test_unknown_never_becomes_satisfied():
    """With no facts at all, no gating condition may read as satisfied."""
    gating = [
        t for t, spec in C.CONDITION_TYPES.items()
        if spec["kind"] not in ("scope", "informational", "enforceability")
    ]
    minimal = {
        "threshold": {"op": ">=", "value": 1},
        "in_set": {"values": ["X"]},
        "not_in_set": {"values": ["X"]},
        "must_be_true": {},
        "date_excluded": {"ranges": [{"from": "2026-01-01", "to": "2026-12-31"}]},
    }
    for t in gating:
        cond = {"type": t, **minimal[C.CONDITION_TYPES[t]["kind"]]}
        assert C.evaluate_condition(cond, {}) == C.UNKNOWN, t


def test_every_condition_type_is_exercised_by_a_vector():
    """A type nobody tests is a type that silently stops working."""
    used = set()
    for group in ("evaluate", "scope"):
        for v in V[group]:
            used.update(c["type"] for c in v["conditions"])
    untested = sorted(set(C.CONDITION_TYPES) - used)
    assert untested == [], f"condition types with no vector: {untested}"


def test_enforceability_is_independent_of_applicability():
    """A non-binding rate can still fail to apply, and vice versa."""
    non_binding = {"type": "non_binding", "source_text": "以实际为准"}
    threshold = {"type": "min_chargeable_weight", "op": ">=", "value": 500}

    out = C.evaluate_conditions([non_binding, threshold], {"chargeable_weight_kg": 100})
    assert out["applicability"] == "not_applicable"
    assert out["enforceability"] == "not_enforceable"

    out = C.evaluate_conditions([threshold], {"chargeable_weight_kg": 600})
    assert out["applicability"] == "applicable"
    assert out["enforceability"] == "enforceable"


def test_unparsed_remark_keeps_its_text_for_a_human():
    """An untypable remark must surface verbatim, not vanish."""
    text = "旺季另议，具体以邮件确认为准"
    out = C.evaluate_conditions([{"type": "unparsed", "source_text": text}], {})
    assert out["enforceability"] == "not_enforceable"
    assert out["enforceability_blockers"][0]["source_text"] == text


@pytest.mark.parametrize("v", V["verify"], ids=ids("verify"))
def test_how_to_verify(v):
    out = C.how_to_verify(v["charge"], v["conditions"],
                          billed_rate_is_zero=v.get("billed_rate_is_zero", False))
    assert out["method"] == v["expect"], f"{v['name']}: {out}"
    assert out["why"], "every verdict explains itself; the report quotes it"


def test_an_unknown_zero_is_never_read_as_free():
    """The expensive one. A card with 1,190 zeros read as free would have the
    auditor expect nothing and call every real charge an overcharge."""
    assert C.zero_meaning([]) == "unknown"
    assert C.how_to_verify("x", [], billed_rate_is_zero=True)["method"] == "no_rate"


def test_zero_means_rejects_an_unknown_value():
    with pytest.raises(C.ConditionError):
        C.zero_meaning([{"type": "zero_means", "value": "probably_free"}])


def test_scope_tracks_which_line_swallowed_which_component():
    conds = [
        {"type": "includes_charges", "scope": "OTHC", "values": ["isps"]},
        {"type": "includes_charges", "scope": "DTHC", "values": ["cmf"]},
    ]
    assert C.scope_of(conds)["included_by_line"] == {"DTHC": ["cmf"], "OTHC": ["isps"]}
    assert "already inside the OTHC line" in C.how_to_verify("isps", conds)["why"]
