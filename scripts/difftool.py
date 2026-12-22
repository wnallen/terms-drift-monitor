#!/usr/bin/env python3
"""Unified diff and changed headings, with a time limit.

difflib has no bound: its cost grows with the product of the two line counts,
and a page of a few hundred thousand repeated short lines keeps it busy for
minutes. The text comes from a third-party page, so one hostile (or merely
enormous) document must not be able to stall the check for every other watch,
or the Docket build for good.

Small inputs are diffed in-process. Larger ones are diffed in a child process
that is stopped at the limit; `bounded` then returns None and the caller says
"no diff" instead of hanging.

Usage (the child): python3 -I scripts/difftool.py OLD_FILE NEW_FILE OLD_LABEL NEW_LABEL
Prints one JSON object: {"headings": [...], "body": "..."}.
"""

from __future__ import annotations

import difflib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# Below this many lines (both texts together) the worst case is a fraction of a second.
IN_PROCESS_MAX_LINES = 4000
TIMEOUT_S = 60


def changed_headings(old: str, new: str) -> list[str]:
    """Headings (nearest preceding '# ...' line) of every region that differs, in document order."""
    a, b = old.splitlines(), new.splitlines()

    def heading_before(lines: list[str], idx: int) -> str:
        for i in range(min(idx, len(lines) - 1), -1, -1):
            if lines[i].startswith("#"):
                return lines[i].lstrip("#").strip()
        return "(before first heading)"

    seen: list[str] = []
    # Default autojunk: without it the matcher is quadratic on pages full of repeated lines
    # (table rows, list markers); headings are advisory, so the coarser match is fine.
    for tag, i1, _i2, j1, _j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag == "equal":
            continue
        for h in (heading_before(b, j1) if b else None, heading_before(a, i1) if a else None):
            if h and h not in seen:
                seen.append(h)
    return seen


def compute(old: str, new: str, old_label: str, new_label: str) -> dict[str, Any]:
    body = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), old_label, new_label, n=3))
    return {"headings": changed_headings(old, new), "body": body}


def bounded(
    old: str, new: str, old_label: str = "a", new_label: str = "b", timeout: float = TIMEOUT_S
) -> dict[str, Any] | None:
    """The diff, or None if it could not be computed within `timeout` seconds."""
    if old.count("\n") + new.count("\n") <= IN_PROCESS_MAX_LINES:
        return compute(old, new, old_label, new_label)
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "old", Path(tmp) / "new"
        a.write_text(old, encoding="utf-8")
        b.write_text(new, encoding="utf-8")
        cmd = [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve()), str(a), str(b), old_label, new_label]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return None
    if r.returncode != 0:
        return None
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return None
    if not (isinstance(out, dict) and isinstance(out.get("headings"), list) and isinstance(out.get("body"), str)):
        return None
    return out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 4:
        print("usage: difftool.py OLD_FILE NEW_FILE OLD_LABEL NEW_LABEL", file=sys.stderr)
        return 2
    old, new = (Path(p).read_text(encoding="utf-8") for p in args[:2])
    json.dump(compute(old, new, args[2], args[3]), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
