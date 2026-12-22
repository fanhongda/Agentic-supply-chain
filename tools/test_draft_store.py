"""Tests for reading draft rows in whatever format the extraction produced.

The librarian's reference asks for YAML; a real extraction of 7,708 rows
emitted JSONL instead, which the tools could not see at all. Supporting what
extractions actually produce is the fix.
"""
from __future__ import annotations

import csv
import json
import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import draft_store as DS  # noqa: E402

ROW = {"row_type": "rate", "rate_card_id": "r1", "service": "AIR",
       "conditions": [{"type": "unparsed", "source_text": "subject to T&C"}],
       "provenance": {"source_document_hash": "h1"}}


def test_yaml_with_a_rows_key(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text(yaml.dump({"rows": [ROW]}, allow_unicode=True), encoding="utf-8")
    assert DS.read(p) == [ROW]


def test_yaml_that_is_a_bare_list(tmp_path):
    p = tmp_path / "d.yml"
    p.write_text(yaml.dump([ROW], allow_unicode=True), encoding="utf-8")
    assert DS.read(p) == [ROW]


def test_jsonl_one_row_per_line(tmp_path):
    """The sensible format above a few hundred rows, and what a real
    extraction actually emitted."""
    p = tmp_path / "d.jsonl"
    p.write_text(json.dumps(ROW, ensure_ascii=False) + "\n", encoding="utf-8")
    assert DS.read(p) == [ROW]


def test_jsonl_tolerates_blank_lines(tmp_path):
    p = tmp_path / "d.jsonl"
    p.write_text("\n" + json.dumps(ROW) + "\n\n", encoding="utf-8")
    assert DS.read(p) == [ROW]


def test_json_with_a_rows_key(tmp_path):
    p = tmp_path / "d.json"
    p.write_text(json.dumps({"rows": [ROW]}), encoding="utf-8")
    assert DS.read(p) == [ROW]


def test_csv_parses_json_in_a_cell(tmp_path):
    """An extraction that flattened nested fields usually wrote JSON there."""
    p = tmp_path / "d.csv"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["rate_card_id", "conditions"])
        w.writeheader()
        w.writerow({"rate_card_id": "r1",
                    "conditions": json.dumps(ROW["conditions"])})
    rows = DS.read(p)
    assert rows[0]["conditions"][0]["type"] == "unparsed"


def test_csv_with_a_bom(tmp_path):
    """Excel writes a BOM, and it must not become part of the first header."""
    p = tmp_path / "d.csv"
    p.write_text("\ufeffrate_card_id,service\nr1,AIR\n", encoding="utf-8")
    assert DS.read(p)[0]["rate_card_id"] == "r1"


# --- round trips --------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".yaml", ".yml", ".json", ".jsonl"])
def test_write_then_read_returns_the_same_rows(tmp_path, suffix):
    p = tmp_path / f"d{suffix}"
    DS.write(p, [ROW])
    assert DS.read(p) == [ROW]


def test_csv_cannot_be_written_back(tmp_path):
    """A flat row cannot carry nested conditions and provenance, so writing
    would silently drop them."""
    p = tmp_path / "d.csv"
    assert not DS.writable(p)
    with pytest.raises(DS.DraftStoreError) as exc:
        DS.write(p, [ROW])
    assert ".jsonl" in str(exc.value), "the message must name the way out"


# --- discovery ----------------------------------------------------------------

def test_discover_finds_every_supported_format(tmp_path):
    (tmp_path / "a.jsonl").write_text(json.dumps(ROW) + "\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text(yaml.dump({"rows": [ROW]}), encoding="utf-8")
    assert len(DS.discover(tmp_path)) == 2


def test_discover_ignores_unrelated_files(tmp_path):
    (tmp_path / "a.jsonl").write_text(json.dumps(ROW) + "\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "sheet.xlsx").write_bytes(b"\x50\x4b\x03\x04")
    assert list(DS.discover(tmp_path)) == [tmp_path / "a.jsonl"]


def test_a_missing_directory_says_what_to_point_at(tmp_path):
    with pytest.raises(DS.DraftStoreError) as exc:
        DS.discover(tmp_path / "nope")
    assert "--dir" in str(exc.value)


def test_an_empty_directory_lists_what_it_found(tmp_path):
    (tmp_path / "sheet.xlsx").write_bytes(b"x")
    with pytest.raises(DS.DraftStoreError) as exc:
        DS.discover(tmp_path)
    assert ".xlsx" in str(exc.value), "say what is there, not just what is missing"
    assert ".jsonl" in str(exc.value), "say what would work"


@pytest.mark.parametrize("name", ["d.yaml", "d.json"])
def test_writing_back_keeps_what_the_file_says_above_its_rows(tmp_path, name):
    path = tmp_path / name
    doc = {"source_document": "card.xlsx", "profile": "dgf-v1", "rows": [{"a": 1}]}
    dump = json.dumps if name.endswith("json") else yaml.dump
    path.write_text(dump(doc), encoding="utf-8")
    DS.write(path, [{"a": 2}])
    after = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert after == {**doc, "rows": [{"a": 2}]}
