#!/usr/bin/env python3
"""Adopt the results of the model-free daily check into the repository.

The daily workflow has two jobs. `check` fetches hostile third-party pages
(sometimes with a headless browser) and so runs with no write token and no
secrets. `publish` holds the token. This script is the gate between them: it
copies from the check job's output ONLY files that fit the monitor's write
lane, and merges ONLY the checker-owned fields of the state file.

    snapshots/<watch-id>/<RUN_TS>.md | .meta.json     append-only
    alerts/<watch-id>/<RUN_TS>/diff.md | changelog.md
    runs/pending/<RUN_TS>.json                         validated, then rebuilt (below)
    register/watch-state.json                          field-level merge

A queued work list is the reviewing agent's roadmap and the source of the
heads-up, so it is not taken on trust. Its shape is checked field by field (no
unknown keys, no free text beyond the checker's own fixed notes and a capped
one-line error), and everything that decides a deadline is replaced with this
job's own reading: register fields from the register, the "last seen unchanged"
time from the committed state file, and the clock table recomputed here.

Anything else in the input — a script, a workflow, a symlink, an oversized
file, a record that would overwrite an existing one — is refused and reported.

Adoption is all or nothing. If anything is refused, nothing is written and the
state file is left alone: adopting the snapshots while refusing the work list
that describes them would record the new text as "seen", and the next check
would report the document unchanged with the change never reviewed. Left
unadopted, tomorrow's check detects it again. Adoption is also idempotent, so
the publish job can reset and retry when a push races with the reviewing agent.

Usage: python3 scripts/publish.py adopt --from DIR
Prints a JSON summary; exits 1 if anything was refused.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
import clocks
from check import CHANGE_STATUSES, Paths, load_state, save_state
from registerlib import ROOT, load_register
from validate_register import ID_RE

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PENDING_BYTES = 1024 * 1024
MAX_STRING = 8000  # register text (a remedy, a clause) rides along in the clock table
TS = r"\d{4}-\d{2}-\d{2}T\d{4}Z"
SLUG = r"[a-z0-9][a-z0-9-]{0,63}"
LANE = (
    re.compile(rf"^snapshots/(?P<id>{SLUG})/{TS}\.(?:md|meta\.json)$"),
    re.compile(rf"^alerts/(?P<id>{SLUG})/{TS}/(?:diff|changelog)\.md$"),
    re.compile(rf"^runs/pending/{TS}\.json$"),
)
STATE_REL = "register/watch-state.json"
# Fields the checker owns. Alert bookkeeping (open_alerts / closed_alerts) belongs to
# the reviewing agent and the prune step, and is never taken from the check job.
CHECK_OWNED: dict[str, tuple[type, ...]] = {
    "last_checked": (str, type(None)),
    "last_hash": (str, type(None)),
    "last_snapshot": (str, type(None)),
    "consecutive_failures": (int,),
    "hash_confirmed_at": (str, type(None)),
}
PENDING_STATUSES = {*CHANGE_STATUSES, "failed"}
PENDING_PATH_KEYS = ("snapshot", "meta", "previous_snapshot", "diff_path", "changelog_path")
PENDING_TOP_KEYS = {"version", "run_ts", "created_at", "repo", "notice_log_errors", "watches"}
PENDING_ITEM_KEYS = {
    *("id", "counterparty", "title", "document_type", "url", "pipeline", "notes", "status", "handoff_reason"),
    *("error", "consecutive_failures", "watch_health_alert_due", "fallback"),
    *("sha256", "from_hash", "to_hash", "already_alerted", "detected_at", "prior_confirmed_at", "clocks"),
    *("reverted_to", "pipeline_differs", "redirected_to_host"),
    *PENDING_PATH_KEYS,
}
MAX_NOTES = 12
# One side of a pipeline_differs pair: a selector, a version or a renderer id, on one line.
MAX_DIFFERS_CHARS = 300
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_HOST = re.compile(r"^[a-z0-9.-]{1,253}$")
_REPO = re.compile(r"^[\w.-]{1,100}/[\w.-]{1,100}$")
# How far a work list's stamps may sit from this job's own clock. A re-run of a failed
# publish job (the artifact lives 7 days) is the widest honest gap.
MAX_RUN_AGE = timedelta(days=7)
MAX_RUN_AHEAD = timedelta(minutes=10)
MAX_RUN_LENGTH = timedelta(hours=3)  # detection happens during the run the file is named after


def known_ids(paths: Paths) -> set[str]:
    reg = load_register(paths.register)
    return {
        w["id"]
        for w in reg.get("watches") or []
        if isinstance(w, dict) and isinstance(w.get("id"), str) and ID_RE.match(w["id"])
    }


def _strings_ok(value: Any, depth: int = 0) -> bool:
    if depth > 6:
        return False
    if isinstance(value, str):
        # Control characters only: register text legitimately holds §, curly quotes and non-breaking spaces.
        return len(value) <= MAX_STRING and all(unicodedata.category(ch) != "Cc" or ch in "\n\t" for ch in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _strings_ok(k) and _strings_ok(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_strings_ok(v, depth + 1) for v in value)
    return value is None or isinstance(value, (bool, int, float))


def _stamp(value: object) -> datetime | None:
    """One of the monitor's own UTC timestamps (2026-11-03T08:23:00Z), or None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _run_time(run_ts: str) -> datetime:
    return datetime.strptime(run_ts, "%Y-%m-%dT%H%MZ").replace(tzinfo=timezone.utc)


def _item_problem(w: dict[str, Any]) -> str | None:
    """Field-by-field shape of one queued item: nothing the checker does not write, nothing free-form."""
    extra = sorted(set(w) - PENDING_ITEM_KEYS)
    if extra:
        return f"has unexpected key(s) {extra[:5]}"
    change = w.get("handoff_reason") == "change"
    if change != (w.get("status") in CHANGE_STATUSES):
        return "has a status that does not fit its handoff reason"
    if w.get("pipeline") not in check.PIPELINES:
        return "names an unknown pipeline"
    notes = w.get("notes")
    if not isinstance(notes, list) or len(notes) > MAX_NOTES:
        return "has a malformed notes list"
    if not all(isinstance(n, str) and any(p.fullmatch(n) for p in check.NOTE_RES) for n in notes):
        return "carries a note the checker does not write"
    error = w.get("error")
    if error is not None and not (
        isinstance(error, str) and len(error) <= check.ERROR_MAX_CHARS and error.isprintable()
    ):
        return "carries an over-long or multi-line error"
    for key in ("sha256", "from_hash", "to_hash"):
        if w.get(key) is not None and not (isinstance(w[key], str) and _SHA256.match(w[key])):
            return f"{key} is not a sha256"
    if change and not (w.get("from_hash") and w.get("to_hash") and _stamp(w.get("detected_at"))):
        return "is a change without hashes or a detection time"
    if w.get("prior_confirmed_at") is not None and _stamp(w["prior_confirmed_at"]) is None:
        return "prior_confirmed_at is not a timestamp"
    host = w.get("redirected_to_host")
    if host is not None and not (isinstance(host, str) and (host == check.UNPRINTABLE_HOST or _HOST.match(host))):
        return "redirected_to_host is not a hostname"
    if w.get("reverted_to") is not None and not re.fullmatch(TS, str(w["reverted_to"])):
        return "reverted_to is not a run stamp"
    differs = w.get("pipeline_differs")
    if differs is not None and not (
        isinstance(differs, dict)
        and set(differs) <= set(check.COMPARABLE_FIELDS)
        and all(
            isinstance(v, list)
            and len(v) == 2
            and all(x is None or (isinstance(x, str) and len(x) <= MAX_DIFFERS_CHARS and x.isprintable()) for x in v)
            for v in differs.values()
        )
    ):
        return "pipeline_differs is malformed"
    fails = w.get("consecutive_failures")
    if fails is not None and (not isinstance(fails, int) or isinstance(fails, bool) or not 0 <= fails < 100_000):
        return "consecutive_failures is not a count"
    for key in ("watch_health_alert_due", "already_alerted"):
        if w.get(key) is not None and not isinstance(w[key], bool):
            return f"{key} is not a flag"
    if w.get("fallback") not in (None, "web_fetch"):
        return "names an unknown fallback"
    return None


def pending_problem(data: Any, ids: set[str], run_ts: str | None = None) -> str | None:
    """Why a queued work list is unacceptable, or None. It becomes the agent's roadmap, so it is checked."""
    if not isinstance(data, dict) or not isinstance(data.get("watches"), list) or not data["watches"]:
        return "not a work list"
    if not _strings_ok(data):
        return "contains over-long or unprintable strings"
    if set(data) - PENDING_TOP_KEYS:
        return "has unexpected top-level keys"
    if data.get("version") != check.PENDING_VERSION:
        return "has an unknown version"
    if run_ts is not None and data.get("run_ts") != run_ts:
        return "is stamped with a different run than its file name"
    if _stamp(data.get("created_at")) is None:
        return "created_at is not a timestamp"
    if data.get("repo") is not None and not (isinstance(data["repo"], str) and _REPO.match(data["repo"])):
        return "names a malformed repository"
    for w in data["watches"]:
        if not isinstance(w, dict) or w.get("id") not in ids:
            return "names a watch that is not in the register"
        if w.get("status") not in PENDING_STATUSES or w.get("handoff_reason") not in ("change", "watch_health"):
            return "has an unexpected status"
        for key in PENDING_PATH_KEYS:
            rel = w.get(key)
            if rel is None:
                continue
            m = next((p.match(str(rel)) for p in LANE[:2] if p.match(str(rel))), None)
            if m is None or m.group("id") != w["id"]:
                return f"{key} points outside the watch's own records"
        why = _item_problem(w)
        if why:
            return why
    return None


def trusted_prior(paths: Paths, entry: dict[str, Any], supplied: object, detected: datetime) -> str | None:
    """When the previous text was last seen unchanged, by THIS job's records.

    Same rule as check.py, read from the committed state file (the check job's copy is
    not consulted for it). The check job's own value is used only when it is earlier —
    earlier is the conservative direction, so it can never push a deadline out.
    """
    own = entry.get("hash_confirmed_at") or (
        entry.get("last_checked") if not entry.get("consecutive_failures") and entry.get("last_hash") else None
    )
    own = own or (check.previous_meta(paths, entry) or {}).get("fetched_at")
    dated = [(dt, str(v)) for v in (own, supplied) if (dt := _stamp(v)) is not None and dt <= detected]
    return min(dated)[1] if dated else None


def rebuild_pending(
    paths: Paths, data: dict[str, Any], run_ts: str, state: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """(the work list as this job vouches for it, None) or (None, why it is refused).

    Whatever decides a deadline or names a document is re-derived here from the
    register, the notice log and the committed state; the check job's version of
    those fields is discarded.
    """
    now, run_at = _stamp(check.utc_now()), _run_time(run_ts)
    if now is None or not (now - MAX_RUN_AGE <= run_at <= now + MAX_RUN_AHEAD):
        return None, "is stamped outside the window this job accepts (clock mismatch or a replayed file)"
    by_id, tz, notices, notice_errors = check.clock_inputs(paths)
    items: list[dict[str, Any]] = []
    for w in data["watches"]:
        watch = by_id.get(str(w["id"]))
        if watch is None:
            return None, "names a watch that is not in the register"
        doc: dict[str, Any] = watch["document"] if isinstance(watch.get("document"), dict) else {}
        item = {k: v for k, v in w.items() if k != "clocks"}
        item.update(
            counterparty=watch.get("counterparty"),
            title=doc.get("title"),
            document_type=doc.get("type"),
            url=doc.get("url"),
        )
        if w.get("handoff_reason") == "change":
            detected = _stamp(w.get("detected_at"))
            if detected is None or not (run_at - timedelta(minutes=1) <= detected <= run_at + MAX_RUN_LENGTH):
                return None, "carries a detection time outside its own run"
            entry: dict[str, Any] = state[w["id"]] if isinstance(state.get(w["id"]), dict) else {}
            item["prior_confirmed_at"] = trusted_prior(paths, entry, w.get("prior_confirmed_at"), detected)
            item["clocks"] = clocks.compute(
                watch,
                detected_at=str(w["detected_at"]),
                prior_confirmed_at=item["prior_confirmed_at"],
                tz=tz,
                notices=notices,
            )
        else:
            item.pop("prior_confirmed_at", None)
        items.append(item)
    return {**data, "notice_log_errors": notice_errors, "watches": items}, None


def plan_files(paths: Paths, src: Path, ids: set[str]) -> tuple[list[tuple[str, bytes]], list[dict[str, str]]]:
    """(files to write as (repo-relative path, bytes), what was refused). Writes nothing."""
    planned: list[tuple[str, bytes]] = []
    refused: list[dict[str, str]] = []
    root = paths.root.resolve()
    state = load_state(paths.state)  # as committed, before this run's fields are merged in

    def refuse(rel: str, why: str) -> None:
        refused.append({"path": rel, "reason": why})

    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src).as_posix()
        if f.is_symlink():
            refuse(rel, "symlink")
            continue
        if f.is_dir() or rel == STATE_REL:
            continue
        m = next((p.match(rel) for p in LANE if p.match(rel)), None)
        if m is None or not f.is_file():
            refuse(rel, "outside the monitor's write lane")
            continue
        wid = m.groupdict().get("id")
        if wid is not None and wid not in ids:
            refuse(rel, "watch id is not in the register")
            continue
        if f.stat().st_size > MAX_FILE_BYTES:
            refuse(rel, "too large")
            continue
        data = f.read_bytes()
        if rel.endswith(".json"):
            try:
                parsed = json.loads(data.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                refuse(rel, "not valid JSON")
                continue
            if not isinstance(parsed, dict):
                refuse(rel, "not a JSON object")
                continue
            if rel.startswith("runs/pending/"):
                why = "too large" if len(data) > MAX_PENDING_BYTES else pending_problem(parsed, ids, f.stem)
                if why:
                    refuse(rel, why)
                    continue
                if (paths.root / rel).is_file():
                    continue  # already queued (a retry): a queued work list is never rewritten
                rebuilt, why = rebuild_pending(paths, parsed, f.stem, state)
                if rebuilt is None:
                    refuse(rel, why or "could not be rebuilt")
                    continue
                data = (json.dumps(rebuilt, indent=2, sort_keys=True) + "\n").encode("utf-8")
        else:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                refuse(rel, "not UTF-8 text")
                continue
        dest = paths.root / rel
        # A symlink anywhere on the way (a committed `alerts/<id>` pointing at scripts/, say)
        # would carry the write out of the lane.
        if dest.is_symlink() or dest.parent.resolve() != (root / rel).parent:
            refuse(rel, "destination is, or sits under, a symlink")
            continue
        if dest.exists():
            if dest.read_bytes() == data:
                continue  # already adopted (a retry)
            refuse(rel, "would overwrite an existing record (snapshots and alert evidence are append-only)")
            continue
        planned.append((rel, data))
    return planned, refused


def _state_value_ok(wid: str, field: str, value: object) -> bool:
    """Is this a value the checker itself could have written for one of its own state fields?"""
    if not isinstance(value, CHECK_OWNED[field]) or isinstance(value, bool):
        return False
    if value is None:
        return True
    if field == "consecutive_failures":
        return isinstance(value, int) and 0 <= value < 100_000
    if not isinstance(value, str) or len(value) > 200:
        return False
    if field == "last_hash":
        return bool(_SHA256.match(value))
    if field == "last_snapshot":
        m = LANE[0].match(value)
        return bool(m and m.group("id") == wid and value.endswith(".md"))
    stamp, now = _stamp(value), _stamp(check.utc_now())
    return stamp is not None and now is not None and stamp <= now + MAX_RUN_AHEAD


def merge_state(current: dict[str, Any], checked: Any, ids: set[str]) -> tuple[dict[str, Any], list[str]]:
    """Take the checker-owned fields of `checked` into `current`; alert lists stay as they are."""
    problems: list[str] = []
    if not isinstance(checked, dict):
        return current, ["state file from the check job is not an object"]
    for wid, entry in checked.items():
        if wid not in ids and wid in current and current[wid] == entry:
            continue  # a watch since removed from the register: its old entry rides along untouched
        if wid not in ids or not isinstance(entry, dict):
            problems.append(f"state entry {str(wid)[:40]!r} ignored: not a registered watch")
            continue
        target = current.get(wid)
        if not isinstance(target, dict):
            target = {"open_alerts": [], "closed_alerts": []}
        for field in CHECK_OWNED:
            if field not in entry:
                continue
            value = entry[field]
            if not _state_value_ok(wid, field, value):
                problems.append(f"{wid}.{field} ignored: unexpected value")
                continue
            target[field] = value
        target.setdefault("open_alerts", [])
        target.setdefault("closed_alerts", [])
        current[wid] = target
    return current, problems


def cmd_adopt(paths: Paths, src: Path) -> dict[str, Any]:
    ids = known_ids(paths)
    planned, refused = plan_files(paths, src, ids)
    state_problems: list[str] = []
    merged: dict[str, Any] | None = None
    state_src = src / STATE_REL
    if state_src.is_symlink():
        state_problems = ["state file from the check job is a symlink"]
    elif state_src.is_file():
        try:
            checked = json.loads(state_src.read_text(encoding="utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            checked, state_problems = None, ["state file from the check job is not valid JSON"]
        if checked is not None:
            merged, state_problems = merge_state(load_state(paths.state), checked, ids)
    # All or nothing (see the module docstring): a partial adoption can hide a change for good.
    held = bool(refused or state_problems)
    adopted: list[str] = []
    if not held:
        for rel, data in planned:
            dest = paths.root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            adopted.append(rel)
        if merged is not None:
            save_state(paths.state, merged)
    pending = sorted(p for p in adopted if p.startswith("runs/pending/"))
    return {
        "adopted": adopted,
        "held_back": [rel for rel, _ in planned] if held else [],
        "refused": refused,
        "state_problems": state_problems,
        "pending": pending,
        "snapshots": sum(1 for p in adopted if p.startswith("snapshots/") and p.endswith(".md")),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("adopt")
    a.add_argument("--from", dest="src", required=True, help="directory holding the check job's lane files")
    args = ap.parse_args(argv)
    out = cmd_adopt(Paths(Path(args.root).resolve()), Path(args.src).resolve())
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 1 if out["refused"] or out["state_problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
