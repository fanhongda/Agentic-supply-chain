"""Read and write extracted draft rows, whatever format they came out in.

The librarian's reference asks for YAML, and for a few hundred rows that is
fine. A real extraction produced 7,708 rows and the agent reasonably emitted
JSONL instead -- which the tools then could not see at all. Supporting what the
extraction actually produces is the fix; insisting on one format is not.

  .yaml / .yml   read and write
  .json          read and write
  .jsonl         read and write   (the sensible choice above a few hundred rows)
  .csv           read only        -- a flat row cannot carry nested conditions
                                     and provenance, so a write would lose them

All three tools shared a copy of this loader before. One copy is enough.
"""
from __future__ import annotations

import csv
import json
import pathlib

import yaml

READABLE = (".yaml", ".yml", ".json", ".jsonl", ".csv")
WRITABLE = (".yaml", ".yml", ".json", ".jsonl")


class DraftStoreError(Exception):
    pass


def _rows_from(doc) -> list | None:
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict) and isinstance(doc.get("rows"), list):
        return doc["rows"]
    return None


def _read_csv(path: pathlib.Path) -> list[dict]:
    """A flat CSV. Nested columns are parsed where they hold JSON, since an
    extraction that flattened them usually wrote JSON into the cell."""
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for raw in csv.DictReader(fh):
            row = {}
            for key, value in raw.items():
                if key is None:
                    continue
                if isinstance(value, str) and value[:1] in "[{":
                    try:
                        value = json.loads(value)
                    except json.JSONDecodeError:
                        pass
                row[key] = value
            rows.append(row)
    return rows


def read(path: pathlib.Path) -> list[dict]:
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        rows = _rows_from(yaml.safe_load(path.read_text(encoding="utf-8")))
    elif suffix == ".json":
        rows = _rows_from(json.loads(path.read_text(encoding="utf-8")))
    elif suffix == ".jsonl":
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
    elif suffix == ".csv":
        rows = _read_csv(path)
    else:
        raise DraftStoreError(f"unsupported draft format: {path.name}")
    return [r for r in (rows or []) if isinstance(r, dict)]


def _header(path: pathlib.Path) -> dict:
    """Everything an existing file says besides its rows.

    An extraction often records the source document or profile once, above
    `rows:`. Writing back only the rows deleted that, and drafts are gitignored,
    so nothing could bring it back.
    """
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        doc = json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError):
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: v for k, v in doc.items() if k != "rows"}


def write(path: pathlib.Path, rows: list[dict]) -> None:
    suffix = path.suffix.lower()
    if suffix not in WRITABLE:
        raise DraftStoreError(
            f"cannot write {path.name}: a flat {suffix} row cannot carry the "
            "nested conditions and provenance these rows hold, so writing would "
            "lose them. Re-emit the extraction as .jsonl and work from that."
        )
    if suffix in (".yaml", ".yml"):
        path.write_text(yaml.dump({**_header(path), "rows": rows}, sort_keys=False,
                                  allow_unicode=True, width=10_000),
                        encoding="utf-8")
    elif suffix == ".json":
        path.write_text(json.dumps({**_header(path), "rows": rows},
                                   ensure_ascii=False, indent=2),
                        encoding="utf-8")
    else:
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                for r in rows), encoding="utf-8")


def discover(directory: pathlib.Path) -> dict[pathlib.Path, list[dict]]:
    """Every draft file under a directory, in a stable order."""
    if not directory.is_dir():
        raise DraftStoreError(
            f"no draft directory at {directory}. Point --dir at the folder "
            "holding the extraction output."
        )
    out = {}
    for path in sorted(p for p in directory.rglob("*")
                       if p.is_file() and p.suffix.lower() in READABLE):
        try:
            rows = read(path)
        except Exception:
            continue          # a stray file in the folder is not an error
        if rows:
            out[path] = rows
    if not out:
        found = sorted({p.suffix.lower() for p in directory.rglob("*") if p.is_file()})
        raise DraftStoreError(
            f"no readable draft rows under {directory}. "
            f"Found file types: {', '.join(found) or 'none'}. "
            f"Supported: {', '.join(READABLE)}."
        )
    return out


def writable(path: pathlib.Path) -> bool:
    return path.suffix.lower() in WRITABLE
