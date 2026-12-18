"""Tests for the skill mirror sync, focused on its diagnostics.

A --check failure is read by someone who did not write the tool, often on
Windows, so what it says matters as much as that it fails.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MIRROR = ROOT / ".github" / "skills"


def run_check():
    return subprocess.run(
        [sys.executable, "tools/sync_skills.py", "--check"],
        cwd=ROOT, capture_output=True, text=True,
    )


def test_a_clean_tree_passes():
    assert run_check().returncode == 0


def test_a_crlf_only_difference_is_named_as_such(tmp_path):
    """The likeliest Windows failure: git status clean, --check failing.

    Reporting it as "out of date" sends someone hunting for a content change
    that does not exist, so the message must name line endings and the fix.
    """
    target = next(MIRROR.rglob("SKILL.md"))
    original = target.read_bytes()
    try:
        target.write_bytes(original.replace(b"\n", b"\r\n"))
        result = run_check()
        assert result.returncode == 1
        err = result.stderr
        assert "line endings" in err
        assert "CRLF" in err
        assert "git reset --hard" in err, "the message must carry the fix"
        assert "out of date:" not in err, (
            "a line-ending difference must not be reported as a content change"
        )
    finally:
        target.write_bytes(original)
    assert run_check().returncode == 0


def test_a_real_content_change_is_still_reported_plainly():
    target = next(MIRROR.rglob("SKILL.md"))
    original = target.read_bytes()
    try:
        target.write_bytes(original + b"\nstray line\n")
        result = run_check()
        assert result.returncode == 1
        assert "out of date:" in result.stderr
        assert "line endings" not in result.stderr
    finally:
        target.write_bytes(original)
