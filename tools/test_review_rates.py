"""Tests for the maker-checker review gate.

The refusals are the point of this tool, so most of these assert that it says
no. A gate that can be talked round is not a gate.
"""
from __future__ import annotations

import argparse
import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import review_rates as RR  # noqa: E402


def row(**kw) -> dict:
    base = dict(
        row_type="rate", status="draft", domain="logistics", rate_card_id="rc-1",
        carrier_id="acme", entity_id="acme_hk", service="FCL",
        lane_key="CNSHA-NLRTM", currency="USD", precedence=20,
        effective_from="2026-01-01", effective_to="2026-06-30",
        submitted_by="rate-librarian", flags=[],
        provenance={"source_document_hash": "h1", "source_text": "s"},
    )
    base.update(kw)
    return base


def make(tmp_path: pathlib.Path, rows: list[dict]) -> pathlib.Path:
    (tmp_path / "d.yaml").write_text(yaml.dump({"rows": rows}, allow_unicode=True),
                                     encoding="utf-8")
    return tmp_path


def args(**kw):
    base = dict(reviewer="checker", file=None, service=None, carrier=None,
                flag=None, reason=None, yes=True, clean=False, override_flag=None)
    base.update(kw)
    return argparse.Namespace(**base)


def reload_rows(tmp_path: pathlib.Path) -> list[dict]:
    return yaml.safe_load((tmp_path / "d.yaml").read_text(encoding="utf-8"))["rows"]


# --- the refusals -------------------------------------------------------------

def test_the_submitter_cannot_approve_their_own_rows(tmp_path):
    d = make(tmp_path, [row(submitted_by="sam")])
    assert RR.cmd_approve(RR.load_files(d), args(reviewer="sam")) == 2
    assert reload_rows(d)[0]["status"] == "draft"


def test_the_submitter_check_ignores_case_and_padding(tmp_path):
    d = make(tmp_path, [row(submitted_by="Sam ")])
    assert RR.cmd_approve(RR.load_files(d), args(reviewer="sam")) == 2


def test_a_blocking_flag_stops_approval(tmp_path):
    # lane_unmapped, not missing_divisor: the latter depends on the service, so
    # it would make this test about the defaults layer rather than the gate.
    d = make(tmp_path, [row(flags=["lane_unmapped"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 2
    assert reload_rows(d)[0]["status"] == "draft"


def test_an_override_needs_a_reason(tmp_path):
    d = make(tmp_path, [row(flags=["zero_ambiguous"])])
    assert RR.cmd_approve(RR.load_files(d),
                          args(override_flag="zero_ambiguous")) == 2


def test_an_override_names_one_flag_only(tmp_path):
    """Overriding one flag must not wave through a second, unexamined one."""
    d = make(tmp_path, [row(flags=["zero_ambiguous", "negative_figure"])])
    assert RR.cmd_approve(
        RR.load_files(d),
        args(override_flag="zero_ambiguous", reason="confirmed free"),
    ) == 2
    assert reload_rows(d)[0]["status"] == "draft"


def test_a_rejection_needs_a_reason(tmp_path):
    d = make(tmp_path, [row()])
    assert RR.cmd_reject(RR.load_files(d), args(reason=None)) == 2


def test_nothing_is_written_without_yes(tmp_path):
    d = make(tmp_path, [row()])
    assert RR.cmd_approve(RR.load_files(d), args(yes=False)) == 0
    assert reload_rows(d)[0]["status"] == "draft"


# --- the happy paths ----------------------------------------------------------

def test_a_different_reviewer_can_approve(tmp_path):
    d = make(tmp_path, [row(submitted_by="sam")])
    assert RR.cmd_approve(RR.load_files(d), args(reviewer="alex")) == 0
    out = reload_rows(d)[0]
    assert out["status"] == "approved"
    assert out["reviewed_by"] == "alex"
    assert out["reviewed_on"]


def test_clean_selects_only_unflagged_rows(tmp_path):
    d = make(tmp_path, [row(rate_card_id="a"),
                        row(rate_card_id="b", flags=["lane_unmapped"])])
    assert RR.cmd_approve(RR.load_files(d), args(clean=True)) == 0
    rows = {r["rate_card_id"]: r["status"] for r in reload_rows(d)}
    assert rows == {"a": "approved", "b": "draft"}


def test_an_override_with_a_reason_records_it(tmp_path):
    d = make(tmp_path, [row(flags=["zero_ambiguous"])])
    assert RR.cmd_approve(
        RR.load_files(d),
        args(override_flag="zero_ambiguous", reason="confirmed free with carrier"),
    ) == 0
    out = reload_rows(d)[0]
    assert out["status"] == "approved"
    assert "confirmed free" in out["review_note"]


def test_an_advisory_flag_does_not_block(tmp_path):
    d = make(tmp_path, [row(flags=["unparsed_remark"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 0
    assert reload_rows(d)[0]["status"] == "approved"


def test_an_already_approved_row_is_left_alone(tmp_path):
    d = make(tmp_path, [row(status="approved", reviewed_by="alex")])
    assert RR.cmd_approve(RR.load_files(d), args(reviewer="other")) == 0
    assert reload_rows(d)[0]["reviewed_by"] == "alex"


def test_filters_narrow_the_selection(tmp_path):
    d = make(tmp_path, [row(rate_card_id="air", service="AIR"),
                        row(rate_card_id="fcl", service="FCL")])
    assert RR.cmd_approve(RR.load_files(d), args(service="AIR")) == 0
    rows = {r["rate_card_id"]: r["status"] for r in reload_rows(d)}
    assert rows == {"air": "approved", "fcl": "draft"}


# --- invariants ---------------------------------------------------------------

def test_every_blocking_flag_explains_itself():
    """The refusal message quotes these, so an empty one helps nobody."""
    assert all(v.strip() for v in RR.BLOCKING_FLAGS.values())


def test_blocking_and_advisory_do_not_overlap():
    assert not (set(RR.BLOCKING_FLAGS) & RR.ADVISORY_FLAGS)


def test_documented_flags_are_all_classified():
    """A flag the librarian can emit but the gate does not know would pass
    through silently, which is the one outcome this tool exists to prevent."""
    doc = (pathlib.Path(__file__).resolve().parent.parent
           / "skills/rate-librarian/references/draft-row-format.md"
           ).read_text(encoding="utf-8")
    import re
    documented = set(re.findall(r"^\| `([a-z_]+)` \|", doc, re.M))
    known = set(RR.BLOCKING_FLAGS) | RR.ADVISORY_FLAGS
    missing = sorted(documented - known)
    assert not missing, f"flags the review gate does not classify: {missing}"
    undocumented = sorted(known - documented)
    assert not undocumented, (
        f"flags the gate knows but the librarian's reference does not list: "
        f"{undocumented}"
    )
    assert len(documented) >= 15, "the flag table looks truncated; check the regex"


def test_a_missing_draft_directory_says_what_to_do(tmp_path):
    with pytest.raises(RR.ReviewError) as exc:
        RR.load_files(tmp_path / "nope")
    assert "--dir" in str(exc.value), "the message must name the flag to fix"


def test_jsonl_drafts_are_read(tmp_path):
    """A real extraction emitted JSONL, not YAML, and the tools saw nothing."""
    import json
    (tmp_path / "d.jsonl").write_text(
        json.dumps(row()) + "\n", encoding="utf-8")
    assert RR.cmd_approve(RR.load_files(tmp_path), args()) == 0


def test_the_same_rows_in_two_formats_are_reported(tmp_path):
    """An extraction often emits CSV and JSONL side by side; counting both
    double-counts every row and reviews each twice."""
    import csv, json
    (tmp_path / "d.jsonl").write_text(json.dumps(row()) + "\n", encoding="utf-8")
    with (tmp_path / "d.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["row_type", "rate_card_id"])
        w.writeheader()
        w.writerow({"row_type": "rate", "rate_card_id": "rc-1"})
    dupes = RR.duplicate_ids(RR.load_files(tmp_path))
    assert "rc-1" in dupes


# --- the defaults layer, as the gate sees it ----------------------------------

def test_a_defaultable_air_flag_no_longer_blocks(tmp_path):
    """The IATA divisor is rank 3 of the precedence ladder, not a gap."""
    d = make(tmp_path, [row(service="AIR", flags=["missing_divisor"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 0
    assert reload_rows(d)[0]["status"] == "approved"


def test_the_same_flag_still_blocks_on_express(tmp_path):
    """Express divisors are carrier-specific; defaulting one misprices the other."""
    d = make(tmp_path, [row(service="EXPRESS", flags=["missing_divisor"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 2
    assert reload_rows(d)[0]["status"] == "draft"


def test_a_non_defaultable_flag_is_unaffected(tmp_path):
    d = make(tmp_path, [row(service="AIR", flags=["lane_unmapped"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 2


def test_defaults_are_surfaced_to_the_reviewer(tmp_path):
    d = make(tmp_path, [row(service="AIR", flags=["missing_divisor"])])
    counted = RR.covered_by_default(RR.load_files(d))
    assert ("AIR", "divisor", 6000, "high") in counted


# --- mis-flags, as distinct from decisions ------------------------------------

def test_a_parameter_the_service_lacks_does_not_block(tmp_path):
    """LCL has no volumetric divisor, so missing_divisor there is a mis-flag."""
    d = make(tmp_path, [row(service="LCL", flags=["missing_divisor"])])
    assert RR.cmd_approve(RR.load_files(d), args()) == 0
    assert reload_rows(d)[0]["status"] == "approved"


def test_a_mis_flag_is_reported_rather_than_ignored(tmp_path):
    """Silently dropping it would hide a fault in the extraction."""
    d = make(tmp_path, [row(service="LCL", flags=["missing_divisor"])])
    assert RR.misflagged(reload_rows(d)[0]) == ["missing_divisor"]


def test_the_same_flag_on_air_is_a_real_default_not_a_mis_flag(tmp_path):
    d = make(tmp_path, [row(service="AIR", flags=["missing_divisor"])])
    assert RR.misflagged(reload_rows(d)[0]) == []
    assert ("AIR", "divisor", 6000, "high") in RR.covered_by_default(RR.load_files(d))


def test_a_mis_flag_is_not_counted_as_a_default(tmp_path):
    """It has no value to show, so reporting it as a filled default would print
    'divisor = None' and mean nothing."""
    d = make(tmp_path, [row(service="LCL", flags=["missing_divisor"])])
    assert RR.covered_by_default(RR.load_files(d)) == {}


def test_the_sample_shows_the_row_not_an_unrelated_fragment():
    """source_text on a missing_divisor row held port codes, which say nothing
    about a missing divisor."""
    r = row(service="AIR", flags=["missing_divisor"])
    r["provenance"] = {"source_text": "Quoted Origin Port Code: 0"}
    sample = RR.sample_for("missing_divisor", r)
    assert "rc-1" in sample
    assert "Quoted Origin Port Code" not in sample


def test_the_sample_shows_the_text_when_the_text_is_the_subject():
    r = row(flags=["zero_ambiguous"])
    r["conditions"] = [{"type": "unparsed",
                        "source_text": "service out of scope, we input as 0"}]
    assert "out of scope" in RR.sample_for("zero_ambiguous", r)
