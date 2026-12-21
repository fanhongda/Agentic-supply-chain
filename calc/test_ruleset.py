"""Tests for the extraction-ruleset fingerprint.

The fingerprint exists to answer one question the document hash cannot: was
this row extracted under the rules we have now. Getting that wrong in either
direction is costly -- too eager and people re-extract for nothing, too lax and
rows keep unparsed remarks that are now typeable, leaving rates unenforceable.
"""
from __future__ import annotations

import pathlib
import shutil

import ruleset as R


def test_the_version_is_stable_across_calls():
    assert R.version() == R.version()


def test_the_version_is_short_enough_to_record_and_read():
    v = R.version()
    assert 8 <= len(v) <= 16 and v.isalnum()


def test_changing_a_rule_input_changes_the_version(tmp_path):
    """A rule change that alters output must invalidate earlier extractions."""
    root = tmp_path / "repo"
    for rel in R.INPUTS:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = R.ROOT / rel
        shutil.copy(src, dst) if src.is_file() else dst.write_text("", encoding="utf-8")
    before = R.version(root)

    target = root / "config/contract-defaults.yaml"
    target.write_text(target.read_text(encoding="utf-8") + "\n# a rule changed\n",
                      encoding="utf-8")
    assert R.version(root) != before


def test_line_endings_do_not_change_the_version(tmp_path):
    """A Windows checkout must not read as a different ruleset from a Linux one,
    or every cross-platform extraction would look stale."""
    root = tmp_path / "repo"
    for rel in R.INPUTS:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = R.ROOT / rel
        dst.write_bytes(src.read_bytes() if src.is_file() else b"")
    before = R.version(root)

    for rel in R.INPUTS:
        p = root / rel
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert R.version(root) == before


def test_a_matching_version_reports_current():
    d = R.describe(R.version())
    assert d["status"] == "current"


def test_a_different_version_reports_stale_and_says_why():
    d = R.describe("0000deadbeef")
    assert d["status"] == "stale"
    assert "unparsed" in d["message"], "the message must say what re-extracting buys"


def test_a_missing_version_is_treated_as_predating_versioning():
    d = R.describe(None)
    assert d["status"] == "unknown"
    assert "older rules" in d["message"]


def test_every_declared_input_exists():
    """A path that silently stops existing would freeze the version."""
    missing = [rel for rel in R.INPUTS if not (R.ROOT / rel).is_file()]
    assert not missing, f"ruleset inputs that do not exist: {missing}"


def test_the_taxonomy_is_part_of_what_is_fingerprinted():
    assert any("conditions" in rel for rel in R.INPUTS)
    assert len(R.condition_types()) >= 25
