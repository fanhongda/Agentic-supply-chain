"""Tests for the local rate coverage tool.

"Covered" must mean the same thing here as in resolution, so these assert the
delegation holds rather than re-implementing the rule.
"""
from __future__ import annotations

import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import rate_inventory as RI  # noqa: E402


def write(tmp_path: pathlib.Path, name: str, rows: list[dict]) -> pathlib.Path:
    p = tmp_path / name
    p.write_text(yaml.dump({"rows": rows}, allow_unicode=True), encoding="utf-8")
    return p


def row(**kw) -> dict:
    base = dict(
        row_type="rate", status="approved", domain="logistics",
        rate_card_id="rc-1", carrier_id="acme", entity_id="acme_hk",
        service="FCL", lane_key="CNSHA-NLRTM", currency="USD",
        precedence=20, effective_from="2026-01-01", effective_to="2026-12-31",
        provenance={"source_document_hash": "abc123"},
    )
    base.update(kw)
    return base


def test_empty_directory_is_not_an_error(tmp_path):
    assert RI.load_rows(tmp_path) == []
    assert RI.cmd_list([]) == 0


def test_rows_load_from_several_files(tmp_path):
    write(tmp_path, "a.yaml", [row(rate_card_id="rc-a")])
    write(tmp_path, "b.yaml", [row(rate_card_id="rc-b", lane_key="CNSHA-DEHAM")])
    rows = RI.load_rows(tmp_path)
    assert {r["rate_card_id"] for r in rows} == {"rc-a", "rc-b"}
    assert all("_file" in r for r in rows)


def test_non_rate_rows_are_ignored(tmp_path):
    write(tmp_path, "a.yaml", [
        row(),
        {"row_type": "alias_proposal", "as_written": "ACME (HK) Ltd"},
        {"row_type": "surcharge", "charge_type": "BAF", "basis": "per_teu"},
    ])
    assert len(RI.load_rows(tmp_path)) == 1


def test_seen_matches_on_content_hash(tmp_path):
    doc = tmp_path / "annex.xlsx"
    doc.write_bytes(b"pretend spreadsheet")
    digest = RI.file_hash(doc)

    rows = [row(provenance={"source_document_hash": digest})]
    assert digest in RI.seen_hashes(rows)
    # A different document with the same name is a different hash.
    doc.write_bytes(b"pretend spreadsheet, revised")
    assert RI.file_hash(doc) not in RI.seen_hashes(rows)


def test_covers_delegates_to_resolution(tmp_path):
    import resolution as R
    rows = [row()]
    q = R.Query(carrier_as_billed="", entity_as_billed="", service="FCL",
                lane_key="CNSHA-NLRTM", currency="USD", shipment_date="2026-06-01",
                carrier_id="acme", entity_id="acme_hk")
    assert R.resolve_rate(q, [RI.to_rate_row(r) for r in rows])["outcome"] == "resolved"

    # Outside the validity period the same lane is not covered, and the gap
    # names the date rather than claiming the lane is missing.
    q_late = R.Query(carrier_as_billed="", entity_as_billed="", service="FCL",
                     lane_key="CNSHA-NLRTM", currency="USD",
                     shipment_date="2027-03-01",
                     carrier_id="acme", entity_id="acme_hk")
    out = R.resolve_rate(q_late, [RI.to_rate_row(r) for r in rows])
    assert out["outcome"] == "no_match"
    assert out["gap"]["reason"] == "no_rate_for_date"


def test_overlapping_validity_is_a_conflict(tmp_path):
    rows = [
        row(rate_card_id="rc-old", effective_from="2026-01-01", effective_to="2026-12-31"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2027-05-31"),
    ]
    pairs = RI.find_conflicts(rows)
    assert len(pairs) == 1
    assert {p["rate_card_id"] for p in pairs[0]} == {"rc-old", "rc-new"}


def test_a_proper_supersede_is_not_a_conflict():
    """The renewal pattern: old row ends the day before the new one starts."""
    rows = [
        row(rate_card_id="rc-old", effective_from="2026-01-01", effective_to="2026-05-31"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2026-12-31"),
    ]
    assert RI.find_conflicts(rows) == []


def test_different_lanes_never_conflict():
    rows = [
        row(rate_card_id="rc-a", lane_key="CNSHA-NLRTM"),
        row(rate_card_id="rc-b", lane_key="CNSHA-DEHAM"),
    ]
    assert RI.find_conflicts(rows) == []


def test_a_spot_quote_does_not_conflict_with_a_contract_rate():
    """Different precedence layers are meant to coexist."""
    rows = [
        row(rate_card_id="rc-annex", precedence=20),
        row(rate_card_id="rc-spot", precedence=10, quote_ref="Q-1",
            effective_from="2026-03-01", effective_to="2026-03-31"),
    ]
    assert RI.find_conflicts(rows) == []


def test_conflicts_exit_code_signals_a_problem(tmp_path, capsys):
    rows = [
        row(rate_card_id="rc-old"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2027-01-31"),
    ]
    assert RI.cmd_conflicts(rows) == 1
    assert RI.cmd_conflicts([row()]) == 0


def test_a_directory_outside_the_repository_works(tmp_path):
    """Real rate files live outside this repo, so this is the normal case."""
    write(tmp_path, "a.yaml", [row()])
    rows = RI.load_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["_file"].endswith("a.yaml")


def test_a_malformed_draft_file_does_not_crash_the_tool(tmp_path):
    (tmp_path / "bad.yaml").write_text("rows: not-a-list\n", encoding="utf-8")
    (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
    write(tmp_path, "good.yaml", [row()])
    assert len(RI.load_rows(tmp_path)) == 1
