#!/usr/bin/env python3
"""Mirror skills/ into .github/skills/ for GitHub Copilot agent mode.

skills/ stays authoritative: it is what `claude plugin eval` runs against, and
the eval suite is the only regression guard we have. .github/skills/ is a
generated mirror, because that is the project skill location the Copilot
harness reads (VS Code: Agent Skills reference, "Skill locations").

Copying rather than symlinking: git symlinks do not survive a Windows checkout
cleanly, and these files are meant to work on the team's Windows machines.
Drift is prevented by `--check` in CI instead.

A skill may carry an optional copilot.yaml overlay whose keys are merged into
the mirrored SKILL.md frontmatter. That keeps Copilot-specific fields -- some of
them experimental -- out of the canonical skill, which other harnesses also read.

Usage:  python3 tools/sync_skills.py [--check]
"""
from __future__ import annotations

import argparse
import pathlib
import re
import shutil
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "skills"
DST = ROOT / ".github" / "skills"
OVERLAY = "copilot.yaml"

# From the Agent Skills reference. A name with invalid characters causes the
# skill to silently fail to load, so this is validated rather than trusted.
RE_NAME = re.compile(r"^[a-z0-9-]{1,64}$")
MAX_DESCRIPTION = 1024

# Fields the reference documents. Anything else is passed through, but flagged,
# since an unknown key is more likely a typo than a new feature.
KNOWN_FIELDS = {
    "name", "description", "argument-hint", "user-invocable",
    "disable-model-invocation", "context",
}

GENERATED_BANNER = (
    "<!-- GENERATED FILE -- do not edit.\n"
    "     Source: skills/{name}/SKILL.md\n"
    "     Regenerate: python3 tools/sync_skills.py -->\n"
)


class SkillError(Exception):
    pass


def split_frontmatter(text: str, where: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise SkillError(f"{where}: no YAML frontmatter")
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as exc:
        raise SkillError(f"{where}: frontmatter is not valid YAML: {exc}") from exc
    if not isinstance(fm, dict):
        raise SkillError(f"{where}: frontmatter is not a mapping")
    return fm, m.group(2)


def validate(fm: dict, body: str, skill_dir: pathlib.Path) -> list[str]:
    """Checks that mirror Copilot's documented constraints. Returns warnings."""
    name = fm.get("name")
    if not name:
        raise SkillError(f"{skill_dir}: frontmatter has no name")
    if not RE_NAME.match(str(name)):
        raise SkillError(
            f"{skill_dir}: name {name!r} must be lowercase letters, numbers and "
            "hyphens only, at most 64 characters -- an invalid name fails to load "
            "silently"
        )
    if name != skill_dir.name:
        raise SkillError(
            f"{skill_dir}: name {name!r} must match the directory name "
            f"{skill_dir.name!r}"
        )

    desc = fm.get("description")
    if not desc:
        raise SkillError(f"{skill_dir}: frontmatter has no description")
    if len(str(desc)) > MAX_DESCRIPTION:
        raise SkillError(
            f"{skill_dir}: description is {len(str(desc))} characters, over the "
            f"{MAX_DESCRIPTION} limit"
        )

    warnings = []
    if "\n" in str(desc):
        warnings.append(f"{skill_dir}: description spans several lines")
    for key in sorted(set(fm) - KNOWN_FIELDS):
        warnings.append(f"{skill_dir}: unrecognized frontmatter field {key!r}")

    # Every reference file the body points the agent at must exist, or the agent
    # follows an instruction to read something that is not there. Lines telling a
    # future maintainer to CREATE a file are not such pointers, so they are
    # skipped -- a warning that always fires is a warning nobody reads.
    for line in body.splitlines():
        if re.search(r"\bcreate\b", line, re.I):
            continue
        for ref in re.findall(r"`(references/[A-Za-z0-9._-]+)`", line):
            if not (skill_dir / ref).exists():
                warnings.append(f"{skill_dir}: body references missing file {ref}")
    return sorted(set(warnings))


def render(fm: dict, body: str, overlay: dict) -> str:
    merged = {**fm, **overlay}
    # Keep name and description first so the file reads the same as the source.
    ordered = {k: merged[k] for k in ("name", "description") if k in merged}
    ordered.update({k: v for k, v in merged.items() if k not in ordered})
    head = yaml.dump(ordered, sort_keys=False, allow_unicode=True,
                     default_flow_style=False, width=10_000).strip()
    banner = GENERATED_BANNER.format(name=merged["name"])
    return f"---\n{head}\n---\n\n{banner}\n{body.lstrip()}"


def build() -> tuple[dict[pathlib.Path, bytes], list[str]]:
    """Compute the whole mirror in memory, so --check never writes."""
    if not SRC.is_dir():
        raise SkillError(f"no skills directory at {SRC}")
    files: dict[pathlib.Path, bytes] = {}
    warnings: list[str] = []

    skill_dirs = sorted(d for d in SRC.iterdir() if (d / "SKILL.md").is_file())
    if not skill_dirs:
        raise SkillError(f"no skills found under {SRC}")

    for d in skill_dirs:
        text = (d / "SKILL.md").read_text(encoding="utf-8")
        if text.startswith("﻿"):
            raise SkillError(f"{d}/SKILL.md starts with a BOM; save it as UTF-8 without one")
        fm, body = split_frontmatter(text, f"{d}/SKILL.md")
        warnings += validate(fm, body, d)

        overlay = {}
        overlay_path = d / OVERLAY
        if overlay_path.is_file():
            overlay = yaml.safe_load(overlay_path.read_text(encoding="utf-8")) or {}
            if not isinstance(overlay, dict):
                raise SkillError(f"{overlay_path}: overlay is not a mapping")
            for key in sorted(set(overlay) - KNOWN_FIELDS):
                warnings.append(f"{overlay_path}: unrecognized field {key!r}")

        files[DST / d.name / "SKILL.md"] = render(fm, body, overlay).encode("utf-8")

        for path in sorted(d.rglob("*")):
            if path.is_dir() or path.name in ("SKILL.md", OVERLAY):
                continue
            files[DST / d.name / path.relative_to(d)] = path.read_bytes()

    return files, warnings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true",
                    help="exit non-zero if the mirror is out of date; writes nothing")
    args = ap.parse_args()

    try:
        files, warnings = build()
    except SkillError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)

    existing = {p for p in DST.rglob("*") if p.is_file()} if DST.exists() else set()
    stale = sorted(existing - set(files))
    changed = sorted(p for p, data in files.items()
                     if not p.exists() or p.read_bytes() != data)

    if args.check:
        if stale or changed:
            # The likeliest cause on a Windows clone made before .gitattributes
            # landed: the file on disk has CRLF, the generator writes LF, and
            # git status stays clean because git compares normalized content.
            # Saying so beats letting someone hunt for a content difference
            # that is not there.
            eol_only = [p for p in changed
                        if p.exists()
                        and p.read_bytes().replace(b"\r\n", b"\n") == files[p]]
            real = [p for p in changed if p not in eol_only]

            for p in real:
                print(f"out of date: {p.relative_to(ROOT)}", file=sys.stderr)
            for p in stale:
                print(f"stale: {p.relative_to(ROOT)}", file=sys.stderr)
            if eol_only:
                print(f"{len(eol_only)} file(s) differ ONLY in line endings "
                      f"(CRLF on disk, LF expected), e.g. "
                      f"{eol_only[0].relative_to(ROOT)}", file=sys.stderr)
                print("That is a checkout made before .gitattributes was added. "
                      "git status stays clean because git compares normalized "
                      "content. Renormalize the working tree:", file=sys.stderr)
                print("    git rm --cached -r . && git reset --hard",
                      file=sys.stderr)
            if real or stale:
                print("\nrun: python3 tools/sync_skills.py", file=sys.stderr)
            return 1
        print(f"{len(files)} files in .github/skills/ are up to date")
        return 0

    for p in stale:
        p.unlink()
    for p, data in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    # Drop any directory the removals emptied.
    if DST.exists():
        for d in sorted((p for p in DST.rglob("*") if p.is_dir()), reverse=True):
            if not any(d.iterdir()):
                d.rmdir()

    print(f"synced {len(files)} files to .github/skills/ "
          f"({len(changed)} written, {len(stale)} removed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
