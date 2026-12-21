"""A fingerprint of the rules that govern an extraction.

The document hash answers "is this the same file". It does not answer the
question that matters once the project is moving: "was this extracted under the
rules we have now". Those are different, and conflating them is costly in one
specific way -- after the condition taxonomy grew by eight types, every row
extracted before that still carries `unparsed` remarks that are now typeable,
and an unparsed remark leaves its rate unenforceable. The rates are approvable
and still cannot support a dispute.

So extraction records this version alongside the document hash, and `seen`
distinguishes "already extracted, nothing to gain" from "extracted under older
rules, re-extracting is worth it".
"""
from __future__ import annotations

import hashlib
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Everything that changes what an extraction produces. Adding an input here
# changes the version for everyone, which is the point: a rule change that
# would alter output should invalidate earlier extractions.
INPUTS = (
    "calc/conditions.py",
    "config/contract-defaults.yaml",
    "skills/rate-librarian/SKILL.md",
    "skills/rate-librarian/references/conditions.md",
    "skills/rate-librarian/references/extraction-rules.md",
    "skills/rate-librarian/references/draft-row-format.md",
    "skills/rate-librarian/references/document-types.md",
    "skills/rate-librarian/references/excel-extraction.md",
)


def _digest(path: pathlib.Path) -> str:
    # Normalise line endings so a Windows checkout does not read as a different
    # ruleset from a Linux one.
    return hashlib.sha256(
        path.read_bytes().replace(b"\r\n", b"\n")
    ).hexdigest()


def version(root: pathlib.Path | None = None) -> str:
    """A short, stable fingerprint of the extraction rules."""
    base = root or ROOT
    h = hashlib.sha256()
    for rel in INPUTS:
        p = base / rel
        h.update(rel.encode())
        h.update(b"\0")
        h.update(_digest(p).encode() if p.is_file() else b"missing")
        h.update(b"\0")
    return h.hexdigest()[:12]


def condition_types() -> list[str]:
    """The taxonomy as it stands, for explaining what a re-extraction buys."""
    import conditions  # local import: keeps this module importable alone
    return sorted(conditions.CONDITION_TYPES)


def describe(recorded: str | None) -> dict:
    """Compare a recorded version against the current rules."""
    current = version()
    if recorded == current:
        return {
            "status": "current",
            "message": "extracted under the rules in force now",
        }
    if not recorded:
        return {
            "status": "unknown",
            "current": current,
            "message": (
                "no ruleset recorded -- this predates ruleset versioning, so it "
                "was almost certainly extracted under older rules"
            ),
        }
    return {
        "status": "stale",
        "recorded": recorded,
        "current": current,
        "message": (
            f"extracted under ruleset {recorded}, current is {current}; "
            "re-extracting may type remarks that were left unparsed"
        ),
    }


if __name__ == "__main__":
    import sys
    if "--verbose" in sys.argv:
        print(f"ruleset {version()}")
        print(f"{len(condition_types())} condition types")
        for rel in INPUTS:
            p = ROOT / rel
            mark = "" if p.is_file() else "  (missing)"
            print(f"  {rel}{mark}")
    else:
        print(version())
