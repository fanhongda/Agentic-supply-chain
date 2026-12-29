"""Drive the quote vectors against the reference implementation."""
from __future__ import annotations

import pathlib

import pytest
import yaml

import quote_check as Q

V = yaml.safe_load((pathlib.Path(__file__).parent / "quote_vectors.yaml")
                   .read_text(encoding="utf-8"))


@pytest.mark.parametrize("v", V["cases"], ids=[v["name"] for v in V["cases"]])
def test_check_quote(v):
    out = Q.check_quote({**V["base"]["quote"], **v.get("quote", {})},
                        {**V["base"]["shipment"], **v.get("shipment", {})})
    exp = v["expect"]
    assert out["outcome"] == exp["outcome"], out
    assert sorted(f["kind"] for f in out["findings"]) == exp["findings"], out
    assert [n.split(":")[0] for n in out["not_checked"]] == exp.get("not_checked", []), out
    if "corrected_total" in exp:
        assert out["corrected_total"] == exp["corrected_total"]
    if "variance" in exp:
        assert Q._dec(out["findings"][0]["variance"], "v") == Q._dec(exp["variance"], "v")


@pytest.mark.parametrize("bad", ["1,250.00", "TBA", float("nan")])
def test_an_unreadable_figure_is_refused_not_skipped(bad):
    quote = {**V["base"]["quote"], "total": bad}
    with pytest.raises(Q.QuoteError):
        Q.check_quote(quote, V["base"]["shipment"])
