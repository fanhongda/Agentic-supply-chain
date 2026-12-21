"""Tests for retyping remarks already captured on draft rows.

The point of the tool is leverage: remarks are boilerplate, so a few distinct
strings cover thousands of rows. The point of its refusals is that leverage
cuts both ways -- a wrong mapping is applied thousands of times too.
"""
from __future__ import annotations

import argparse
import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "calc"))
import conditions as C  # noqa: E402
import retype_remarks as RT  # noqa: E402


def row(remark: str | None, rid: str = "r1") -> dict:
    conds = [{"type": "unparsed", "source_text": remark}] if remark else []
    return dict(row_type="rate", status="draft", rate_card_id=rid,
                carrier_id="acme", service="FCL", conditions=conds,
                flags=["unparsed_remark"] if remark else [])


def make(tmp_path: pathlib.Path, rows: list[dict]) -> pathlib.Path:
    (tmp_path / "d.yaml").write_text(yaml.dump({"rows": rows}, allow_unicode=True),
                                     encoding="utf-8")
    return tmp_path


def reload_rows(tmp_path: pathlib.Path) -> list[dict]:
    return yaml.safe_load((tmp_path / "d.yaml").read_text(encoding="utf-8"))["rows"]


def write_mapping(tmp_path: pathlib.Path, mapping: dict) -> pathlib.Path:
    p = tmp_path / "m.yaml"
    p.write_text(yaml.dump(mapping, allow_unicode=True), encoding="utf-8")
    return p


def apply_args(mapping, yes=True):
    return argparse.Namespace(mapping=mapping, yes=yes)


# --- the leverage -------------------------------------------------------------

def test_many_rows_collapse_to_few_strings(tmp_path):
    d = make(tmp_path, [row("All rates subject to T&C", f"r{i}") for i in range(50)]
                       + [row("NA", f"n{i}") for i in range(10)])
    counts = RT.distinct_unparsed(RT.load_files(d))
    assert dict(counts) == {"All rates subject to T&C": 50, "NA": 10}


def test_one_mapping_entry_updates_every_row_carrying_it(tmp_path):
    d = make(tmp_path, [row("NA", f"n{i}") for i in range(25)])
    m = write_mapping(tmp_path, {"NA": [{"type": "no_condition", "source_text": "NA"}]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 0
    rows = reload_rows(d)
    assert all(r["conditions"][0]["type"] == "no_condition" for r in rows)


def test_retyping_makes_a_rate_enforceable(tmp_path):
    """The whole reason to do this: an unparsed remark blocks enforcement, so
    the rate can be approved and still cannot support a dispute."""
    before = C.evaluate_conditions([{"type": "unparsed", "source_text": "NA"}], {})
    assert before["enforceability"] == "not_enforceable"

    d = make(tmp_path, [row("NA")])
    m = write_mapping(tmp_path, {"NA": [{"type": "no_condition", "source_text": "NA"}]})
    RT.cmd_apply(RT.load_files(d), apply_args(m))
    after = C.evaluate_conditions(reload_rows(d)[0]["conditions"], {})
    assert after["enforceability"] == "enforceable"


def test_one_remark_can_become_several_conditions(tmp_path):
    """"500kgs以上，仅限普货，不含燃油" is three conditions, not one."""
    text = "500kgs and above, general cargo only, excludes fuel"
    d = make(tmp_path, [row(text)])
    m = write_mapping(tmp_path, {text: [
        {"type": "min_chargeable_weight", "op": ">=", "value": 500, "source_text": text},
        {"type": "commodity_excluded", "values": ["DG"], "source_text": text},
        {"type": "excludes_charges", "values": ["fuel"], "source_text": text},
    ]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 0
    assert len(reload_rows(d)[0]["conditions"]) == 3


# --- the refusals -------------------------------------------------------------

def test_an_invented_condition_type_is_refused(tmp_path):
    """Applied at this leverage, a type nothing can evaluate is worse than
    leaving the remark unparsed: unparsed is at least honest about being unread."""
    d = make(tmp_path, [row("NA")])
    m = write_mapping(tmp_path, {"NA": [{"type": "probably_fine", "source_text": "NA"}]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 2
    assert reload_rows(d)[0]["conditions"][0]["type"] == "unparsed"


def test_a_condition_without_source_text_is_refused(tmp_path):
    """source_text is what gets quoted back to a carrier in a dispute."""
    d = make(tmp_path, [row("NA")])
    m = write_mapping(tmp_path, {"NA": [{"type": "no_condition"}]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 2


def test_an_empty_replacement_is_refused(tmp_path):
    """Dropping a remark silently is the failure this whole area guards against."""
    d = make(tmp_path, [row("NA")])
    m = write_mapping(tmp_path, {"NA": []})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 2


def test_nothing_is_written_without_yes(tmp_path):
    d = make(tmp_path, [row("NA")])
    m = write_mapping(tmp_path, {"NA": [{"type": "no_condition", "source_text": "NA"}]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m, yes=False)) == 0
    assert reload_rows(d)[0]["conditions"][0]["type"] == "unparsed"


def test_leaving_a_remark_unparsed_is_a_valid_answer(tmp_path):
    """Some remarks genuinely cannot be typed, and saying so is honest."""
    d = make(tmp_path, [row("see attachment 3")])
    m = write_mapping(tmp_path, {"see attachment 3":
                                 [{"type": "unparsed", "source_text": "see attachment 3"}]})
    assert RT.cmd_apply(RT.load_files(d), apply_args(m)) == 0
    assert reload_rows(d)[0]["conditions"][0]["type"] == "unparsed"


def test_remarks_absent_from_the_mapping_are_left_alone(tmp_path):
    d = make(tmp_path, [row("mapped", "a"), row("unmapped", "b")])
    m = write_mapping(tmp_path, {"mapped": [{"type": "no_condition",
                                             "source_text": "mapped"}]})
    RT.cmd_apply(RT.load_files(d), apply_args(m))
    rows = {r["rate_card_id"]: r["conditions"][0]["type"] for r in reload_rows(d)}
    assert rows == {"a": "no_condition", "b": "unparsed"}


def test_already_typed_conditions_are_not_disturbed(tmp_path):
    d = make(tmp_path, [dict(row("NA"), conditions=[
        {"type": "all_in", "source_text": "all-in"},
        {"type": "unparsed", "source_text": "NA"},
    ])])
    m = write_mapping(tmp_path, {"NA": [{"type": "no_condition", "source_text": "NA"}]})
    RT.cmd_apply(RT.load_files(d), apply_args(m))
    types = [c["type"] for c in reload_rows(d)[0]["conditions"]]
    assert types == ["all_in", "no_condition"]


def test_the_skeleton_lists_every_known_type(tmp_path):
    """Whoever fills it in should not have to go looking for the vocabulary."""
    d = make(tmp_path, [row("NA")])
    out = tmp_path / "skeleton.yaml"
    RT.cmd_list(RT.load_files(d), argparse.Namespace(out=out))
    text = out.read_text(encoding="utf-8")
    for t in ("zero_means", "terms_reference", "minimum_charge_for"):
        assert t in text
