#!/usr/bin/env python3
"""Deterministic phase of a Terms Drift Monitor run.

Does everything in the run methodology that needs no judgment, for every
active watch, in one process:

  lint the register -> prune alerts whose GitHub issue is closed -> curl each
  document -> normalize via scripts/normalize.py -> compare the hash with the
  previous snapshot (same pipeline/normalizer/selector/extractor only) ->
  write the snapshot + meta -> write a unified diff for changed watches ->
  update register/watch-state.json -> emit a JSON work list.

The agent then spends its budget only on what the work list reports as
`changed`, `pipeline_changed` or `failed`. An unchanged register costs one
tool call instead of several per watch.

Usage:
    python3 scripts/check.py run [--handoff] [--run-ts TS] [--work-dir DIR] [--no-prune] [--only ID ...]
    python3 scripts/check.py pending [--no-prune]        # the reviewing agent's work list
    python3 scripts/check.py resolve RUN_TS [RUN_TS ...] # drop handled handoffs from the queue
    python3 scripts/check.py prune                       # move alerts with closed issues to closed_alerts
    python3 scripts/check.py ingest ID --raw FILE --run-ts TS [--pipeline web_fetch] [--format text]
    python3 scripts/check.py record-alert ID --run-ts DETECTED_RUN_TS --severity S
                                         [--issue-url URL] [--conservative-deadline YYYY-MM-DD]

`run --handoff` is the daily model-free check (.github/workflows/daily-check.yml):
anything that needs judgment — a change, or a watch crossing the failure
threshold — is queued in runs/pending/<RUN_TS>.json with its diff copied to
alerts/<id>/<RUN_TS>/, and the reviewing agent is woken only then. `pending`
is how the agent reads that queue; it never fetches.

Watches with `document.fetch: rendered` are fetched with a headless browser
(scripts/render.py) instead of curl. Either way, an html fetch that yields
almost no text is a failed fetch, not a document.

`record-alert` appends a reviewed item's alert to the watch's `open_alerts`, so
the state file is never edited by hand. The hashes come from the queued item in
runs/pending/<DETECTED_RUN_TS>.json, not from the caller; a transition that is
already alerted (or a second open watch-health alert) is refused.

`ingest` pushes a document the agent fetched some other way (the web_fetch
fallback) through the identical normalize/compare/snapshot/state path, so no
bookkeeping is ever done by hand. Both commands print the work list as JSON on
stdout and a one-line summary on stderr. Fetch failures are data (recorded in
the state file and the work list), not exit codes; the exit code is non-zero
only when the run itself cannot proceed (unparseable register, missing tools).

Writes only inside the agent's lane: snapshots/, the work directory, and
register/watch-state.json. Diffs go to the work directory; the agent copies
the ones that merit it into alerts/<id>/<RUN_TS>/.

The work list is the agent's trusted roadmap, so it carries no text taken from
a fetched page: register fields, statuses, hashes, paths and counts only. Page-
derived values (the effective URL after redirects, the page's own "last
updated" line, the headings that changed) live in the snapshot meta and the
diff file, which the agent reads as untrusted data in the phases that need them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import clocks
import difftool
import drill
import normalize
import yaml
from difftool import changed_headings  # noqa: F401 — part of this module's surface (the Docket, tests)
from registerlib import ROOT, load_register
from validate_register import ID_RE, STATUSES, LintReport, lint_report

USER_AGENT = "TermsDriftMonitor/1.0"
CURL_TIMEOUT_S = 60
CURL_RETRY_PAUSE_S = 3  # an immediate retry meets the same blip; a short pause often does not
FETCH_WORKERS = 4
CURL_MAX_BYTES = 25 * 1024 * 1024  # a terms document is KB, not tens of MB; beyond this it is a fetch failure
NORMALIZER_TIMEOUT_S = 120
# Diffing is unbounded on large repetitive text (scripts/difftool.py): past this, no diff.
DIFF_TIMEOUT_S = 60
DIFF_UNAVAILABLE = "(no diff: it could not be computed in time — compare the two snapshot files directly)"
# RUN_TS is a path segment under snapshots/<id>/ — it must be exactly the skill's
# YYYY-MM-DDTHHMMZ so it can never traverse out of the lane and always sorts chronologically.
RUN_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{4}Z$")
# Meta fields that must agree before two hashes are compared (run skill, Phase 1.4).
COMPARABLE_FIELDS = ("pipeline", "normalizer_version", "selector", "extractor", "renderer")
WATCH_HEALTH_THRESHOLD = 3
RENDER_TIMEOUT_S = 150
# Health check: an HTML "document" with less text than this is almost always a JavaScript
# shell, a bot-block interstitial or a consent wall, not terms. Override per watch with
# document.min_chars when a document really is that short.
MIN_TEXT_CHARS = 300
# A change that removes more than this share of the text is flagged for a human look.
SHRINK_RATIO = 0.5
# Text inside <aside>/<form>/<label>/… within the document region is dropped by the normalizer
# and so is not monitored. Past this much (and this share of the kept text) it is flagged.
DROPPED_NOTE_MIN_CHARS = 300
DROPPED_NOTE_RATIO = 0.05
# A page with a link to a PDF or Word file for every this-many characters of text (or fewer) is an
# index of documents. Measured: a vendor's download page ran at under 100 characters a link, a long
# terms page with a few linked annexes at over 15,000.
DOWNLOAD_NOTE_CHARS_PER_LINK = 1500
CHANGE_STATUSES = ("changed", "pipeline_changed")
PENDING_VERSION = 1
ALERT_LABEL = "amendment-alert"
STATE_DEFAULTS: dict[str, Any] = {
    "last_checked": None,
    "last_hash": None,
    "last_snapshot": None,
    "consecutive_failures": 0,
    "hash_confirmed_at": None,
    "open_alerts": [],
    "closed_alerts": [],
}
# A charset is passed to normalize.py as `--charset NAME`: it must look like a codec
# name (no leading dash, no shell-ish characters) — the header is server-controlled.
_CHARSET_RE = re.compile(r"""charset\s*=\s*["']?([A-Za-z0-9][\w.:-]*)""", re.I)
_CONTENT_TYPE_RE = re.compile(r"^content-type:\s*(.+)$", re.I | re.M)
# Issue URL paths the agent may have recorded: the html form (github.com/o/r/issues/7)
# and the API form (api.github.com/repos/o/r/issues/7). Matched against the URL *path*
# only, so a `?query` or `#issuecomment-…` fragment never hides the number.
_ISSUE_PATH_RE = {
    "github.com": re.compile(r"^/([^/]+)/([^/]+)/issues/(\d+)/?$"),
    "api.github.com": re.compile(r"^/repos/([^/]+)/([^/]+)/issues/(\d+)/?$"),
}
# What the work list may say about a redirect target: a hostname, nothing freer.
_HOSTNAME_RE = re.compile(r"^[a-z0-9.-]{1,253}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ERROR_MAX_CHARS = 300
SEVERITIES = ("material", "substantive", "administrative", "cosmetic")
PIPELINES = ("curl", "browser", "web_fetch", drill.PIPELINE)
UNPRINTABLE_HOST = "(unprintable host)"
# Every sentence this file can put in a result's `notes`. The publish gate (scripts/publish.py)
# refuses a queued work list holding any other note, so the fetch job cannot hand the reviewing
# agent free text. Add a pattern here whenever a new note is appended below
# (tests/test_daily.py counts the appends against this tuple).
NOTE_RES = tuple(
    re.compile(p)
    for p in (
        r"URL redirected to non-registered host (?:[a-z0-9.-]{1,253}|\(unprintable host\)) — add it to the register "
        r"so the allowlist covers it \(full effective_url in the snapshot meta\)",
        r"document\.title not found in fetched text — verify it is still the same document",
        r"content reverted to snapshot \d{4}-\d{2}-\d{2}T\d{4}Z — site may serve variants; "
        r"recommend setting document\.selector",
        r"previous snapshot file missing — diff is against empty text",
        r"text shrank from \d{1,9} to \d{1,9} characters — verify the page still serves the whole document "
        r"\(a moved document, a consent wall or a partial render looks like this\)",
        r"change_log_url could not be fetched — no changelog evidence for the posting date",
        r"change_log_url could not be normalized — no changelog evidence for the posting date",
        r"the diff could not be computed in time — the document is unusually large or repetitive; "
        r"compare the two snapshots directly",
        r"\d{1,9} characters of text inside the document region sit in elements the normalizer drops "
        r"\(aside, form, label, button, …\) and are NOT monitored — verify no terms are there, or narrow "
        r"document\.selector",
        r"\d{1,9} links to downloadable files \(PDF or Word\) in \d{1,9} characters of text — this page looks like "
        r"an index of documents, not the document: a change inside a file will NOT be seen\. Watch the file "
        r"itself \(document\.format: pdf\) if the terms are in it",
    )
)
# Best-effort evidence of the page's own posting date, for the clock phase.
_DATE_LINE_RE = re.compile(r"\b(effective|last (?:updated|modified|revised)|updated on|revised on|version)\b", re.I)


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def register(self) -> Path:
        return self.root / "register" / "watch-register.yaml"

    @property
    def state(self) -> Path:
        return self.root / "register" / "watch-state.json"

    @property
    def snapshots(self) -> Path:
        return self.root / "snapshots"

    @property
    def normalizer(self) -> Path:
        return self.root / "scripts" / "normalize.py"

    @property
    def dev_requirements(self) -> Path:
        return self.root / "requirements-dev.txt"

    @property
    def renderer(self) -> Path:
        return self.root / "scripts" / "render.py"

    @property
    def notice_log(self) -> Path:
        return self.root / "register" / "notice-log.yaml"

    @property
    def alerts(self) -> Path:
        return self.root / "alerts"

    @property
    def pending(self) -> Path:
        return self.root / "runs" / "pending"


@dataclass
class Fetched:
    ok: bool
    effective_url: str | None = None
    charset: str | None = None
    error: str | None = None
    renderer: str | None = None


# --- small helpers -----------------------------------------------------------


def run_ts_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%MZ")


def check_run_ts(run_ts: str) -> str:
    if not RUN_TS_RE.match(run_ts):
        raise SystemExit(f"--run-ts {run_ts!r} must be YYYY-MM-DDTHHMMZ (UTC), e.g. {run_ts_now()}")
    return run_ts


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def pinned_pypdf(paths: Paths) -> str | None:
    """The pypdf version production snapshots must be built with (single source: requirements-dev.txt)."""
    try:
        text = paths.dev_requirements.read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^pypdf==(\S+)$", text, re.M)
    return m.group(1) if m else None


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8") or "{}")
    return data if isinstance(data, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    """Atomic replace so a crash mid-run never leaves a truncated state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".watch-state.", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def state_entry(state: dict[str, Any], wid: str) -> dict[str, Any]:
    entry = state.get(wid)
    if not isinstance(entry, dict):
        entry = {}
    for k, v in STATE_DEFAULTS.items():
        entry.setdefault(k, list(v) if isinstance(v, list) else v)
    state[wid] = entry
    return entry


def repo_slug(root: Path) -> str | None:
    """owner/repo from the origin remote, for the issues API."""
    try:
        url = subprocess.check_output(
            ["git", "-C", str(root), "remote", "get-url", "origin"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    m = re.search(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def clean_error(msg: str) -> str:
    """One printable line, capped: tool stderr can echo server-controlled text (a reason
    phrase, a Location header), and the work list must stay a roadmap, not a page."""
    flat = " ".join(msg.split())
    flat = "".join(ch for ch in flat if ch.isprintable())
    return flat if len(flat) <= ERROR_MAX_CHARS else flat[: ERROR_MAX_CHARS - 1] + "…"


# --- alert pruning (Phase 0.5) ------------------------------------------------


def closed_issues(slug: str) -> dict[int, str]:
    """{issue number: closed_at} for every closed alert issue — one list call per 100 issues
    instead of one GET per open alert. Run from GitHub Actions: the agent's sandbox has no issues access."""
    out: dict[int, str] = {}
    for page in range(1, 6):
        url = f"https://api.github.com/repos/{slug}/issues?labels={ALERT_LABEL}&state=closed&per_page=100&page={page}"
        headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
        token = os.environ.get("GITHUB_TOKEN")  # the workflow token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            items = json.load(resp)
        for it in items:
            if isinstance(it, dict) and "pull_request" not in it:
                out[int(it["number"])] = str(it.get("closed_at"))
        if len(items) < 100:
            break
    return out


def issue_ref(url: object) -> tuple[str, int] | None:
    """(owner/repo lowercased, issue number) for a GitHub issue URL, else None.

    Accepts the html and API forms, ignores query strings and fragments, and
    rejects anything else (a pull request, another host) rather than guessing.
    """
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return None
    pattern = _ISSUE_PATH_RE.get((parsed.hostname or "").lower())
    m = pattern.match(parsed.path) if pattern else None
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}".lower(), int(m.group(3))


def alert_display(alert: dict[str, Any], slug: str | None) -> dict[str, str | None]:
    """What a stored alert may show a person: (severity, conservative_deadline, issue_url), each
    checked again here.

    `record-alert` validates these on the way in, but register/watch-state.json is in the
    reviewing agent's write lane and can be edited directly. The digest and the Docket print
    these fields to lawyers, so a value that is not a severity, a real date, or an issue in
    this repository is shown as absent rather than as written.
    """
    severity = alert.get("severity")
    deadline = alert.get("conservative_deadline")
    try:
        ok = isinstance(deadline, str) and datetime.strptime(deadline, "%Y-%m-%d").strftime("%Y-%m-%d") == deadline
    except ValueError:
        ok = False
    url = alert.get("issue_url")
    ref = issue_ref(url) if isinstance(url, str) and url.startswith("https://") and len(url) <= 300 else None
    if ref is not None and slug and ref[0] != slug.lower():
        ref = None
    return {
        "severity": severity if severity in SEVERITIES else None,
        "conservative_deadline": str(deadline) if ok else None,
        "issue_url": str(url) if ref is not None else None,
    }


def prune_alerts(state: dict[str, Any], closed: dict[int, str], slug: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Move open alerts whose issue in *this* repository is closed to closed_alerts.

    Returns (moved alert ids, alerts whose issue_url this run cannot act on).
    Issue numbers are only meaningful within one repository, so an alert whose
    issue lives elsewhere — or whose issue_url is not an issue URL at all —
    is left open and reported, never matched by number alone. Alerts with no
    issue_url are the documented "open until a human removes them" case and are
    not reported.
    """
    moved: list[str] = []
    unprunable: list[dict[str, Any]] = []
    for wid, entry in state.items():
        if not isinstance(entry, dict):
            continue
        still_open: list[dict[str, Any]] = []
        for alert in entry.get("open_alerts") or []:
            ref = issue_ref(alert.get("issue_url")) if alert.get("issue_url") else None
            if ref is not None and ref[0] == slug.lower() and ref[1] in closed:
                closed_alert = {**alert, "closed_at": closed[ref[1]]}
                entry.setdefault("closed_alerts", []).append(closed_alert)
                moved.append(str(closed_alert.get("id") or wid))
                continue
            if alert.get("issue_url") and (ref is None or ref[0] != slug.lower()):
                unprunable.append(
                    {
                        "id": str(alert.get("id") or wid),
                        "issue_url": str(alert["issue_url"]),
                        "reason": "not a GitHub issue URL" if ref is None else f"issue belongs to {ref[0]}, not {slug}",
                    }
                )
            still_open.append(alert)
        entry["open_alerts"] = still_open
    return moved, unprunable


# --- fetch + normalize (Phase 1.1 / 1.3) -----------------------------------


def fetch(url: str, raw_path: Path, hdr_path: Path) -> Fetched:
    """curl the document to raw_path; retry once. Headers land in hdr_path."""
    cmd = [
        "curl", "-fsSL", "--max-time", str(CURL_TIMEOUT_S), "--max-filesize", str(CURL_MAX_BYTES),
        "--proto-redir", "=https", "-A", USER_AGENT,
        "-D", str(hdr_path), "-w", "%{url_effective}", "-o", str(raw_path), url,
    ]  # fmt: skip
    error = "unknown"
    for attempt in range(2):
        if attempt:
            time.sleep(CURL_RETRY_PAUSE_S)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=CURL_TIMEOUT_S + 15, check=False)
        except FileNotFoundError:
            return Fetched(False, error="curl is not installed")
        except subprocess.TimeoutExpired:
            error = "curl timed out"
            continue
        if r.returncode == 0 and raw_path.exists():
            # curl --max-filesize only aborts when the size is known up front; a chunked or
            # close-delimited response with no Content-Length slips past it and would then be
            # read whole into memory by normalize.py. Enforce the cap on what actually landed.
            if raw_path.stat().st_size > CURL_MAX_BYTES:
                return Fetched(False, error=f"document exceeds {CURL_MAX_BYTES} bytes")
            try:
                headers = hdr_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                headers = ""
            return Fetched(True, effective_url=r.stdout.strip() or url, charset=charset_from_headers(headers))
        error = (r.stderr.strip().splitlines() or [f"curl exit {r.returncode}"])[-1]
    return Fetched(False, error=error)


def render_fetch(paths: Paths, url: str, raw_path: Path) -> Fetched:
    """Fetch with the headless browser (scripts/render.py) for `document.fetch: rendered` watches."""
    cmd = [sys.executable, str(paths.renderer), url, str(raw_path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=RENDER_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return Fetched(False, error=f"browser render exceeded {RENDER_TIMEOUT_S}s")
    if r.returncode != 0 or not raw_path.exists():
        return Fetched(False, error=(r.stderr.strip().splitlines() or [f"render.py exit {r.returncode}"])[-1])
    try:
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return Fetched(False, error="render.py produced no result line")
    renderer = str(info.get("renderer") or "")
    if not re.fullmatch(r"[\w.=+-]{1,64}", renderer):
        return Fetched(False, error="render.py reported an unusable renderer id")
    return Fetched(True, effective_url=str(info.get("effective_url") or url), charset="utf-8", renderer=renderer)


def charset_from_headers(dump: str) -> str | None:
    """Charset of the FINAL response in a `curl -D` dump (one header block per hop, blank-line separated).

    An intermediate redirect's Content-Type must not decide how the body is decoded.
    """
    blocks = [b for b in re.split(r"\r?\n\r?\n", dump.strip()) if b.strip()]
    if not blocks:
        return None
    types = _CONTENT_TYPE_RE.findall(blocks[-1])
    if not types:
        return None
    m = _CHARSET_RE.search(types[-1])
    return m.group(1) if m else None


def run_normalizer(
    paths: Paths, raw: Path, fmt: str, selector: str | None, charset: str | None, norm: Path, meta: Path
) -> str | None:
    """Invoke scripts/normalize.py exactly as the skill does; return an error message or None."""
    cmd = [sys.executable, "-X", "utf8", str(paths.normalizer), str(raw), "--format", fmt, "--meta", str(meta)]
    if selector and fmt == "html":
        cmd += ["--select", selector]
    if charset:
        cmd += ["--charset", charset]
    try:
        with open(norm, "w", encoding="utf-8") as out:
            r = subprocess.run(
                cmd, stdout=out, stderr=subprocess.PIPE, text=True, check=False, timeout=NORMALIZER_TIMEOUT_S
            )
    except subprocess.TimeoutExpired:
        norm.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        return f"normalize.py exceeded {NORMALIZER_TIMEOUT_S}s on {raw.name} — treat as a fetch failure"
    if r.returncode != 0:
        norm.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        return (r.stderr.strip().splitlines() or [f"normalize.py exit {r.returncode}"])[-1]
    return None


def downloads_are_notable(links: object, kept_chars: int) -> bool:
    """Does the page link to so many downloadable files, for the text it holds, that it is an index of them?"""
    return (
        isinstance(links, int)
        and not isinstance(links, bool)
        and links >= 1
        and links * DOWNLOAD_NOTE_CHARS_PER_LINK >= kept_chars
    )


def dropped_is_notable(dropped: object, kept_chars: int) -> bool:
    """Is the text the normalizer dropped inside the document region large enough to say so?"""
    return (
        isinstance(dropped, int)
        and not isinstance(dropped, bool)
        and dropped >= max(DROPPED_NOTE_MIN_CHARS, DROPPED_NOTE_RATIO * kept_chars)
    )


def page_last_updated(text: str) -> str | None:
    for line in text.splitlines():
        if _DATE_LINE_RE.search(line) and re.search(r"\d", line):
            return line.strip()[:200]
    return None


# --- diffing (Phase 2.1) ------------------------------------------------------


def write_diff(path: Path, wid: str, run_ts: str, old_path: str, new_path: str, old: str, new: str) -> list[str] | None:
    """Write the diff file; return the changed headings, or None if the diff ran out of time
    (the file then says so and points at the two snapshots)."""
    parts = difftool.bounded(old, new, old_path, new_path, DIFF_TIMEOUT_S)
    headings: list[str] = [str(h) for h in parts["headings"]] if parts else []
    body = str(parts["body"]) if parts else DIFF_UNAVAILABLE
    lines = [
        f"# Diff — {wid} — {run_ts}",
        "",
        f"Previous: `{old_path}`",
        f"Current:  `{new_path}`",
        "",
        "## Changed sections",
        *(f"- {h}" for h in headings),
        "",
        "## Unified diff",
        "",
        "````diff",
        body.rstrip("\n"),
        "````",
        "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return headings if parts else None


# --- per-watch pipeline (Phase 1) ---------------------------------------------


def snapshot_metas(paths: Paths, wid: str) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for p in sorted((paths.snapshots / wid).glob("*.meta.json")):
        try:
            meta = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict):
            out.append((p.name[: -len(".meta.json")], meta))
    return out


def previous_meta(paths: Paths, entry: dict[str, Any]) -> dict[str, Any] | None:
    last = entry.get("last_snapshot")
    if not last:
        return None
    meta_path = paths.root / str(last).replace(".md", ".meta.json")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def already_alerted(entry: dict[str, Any], from_hash: str | None, to_hash: str) -> bool:
    for alert in (entry.get("open_alerts") or []) + (entry.get("closed_alerts") or []):
        if alert.get("from_hash") == from_hash and alert.get("to_hash") == to_hash:
            return True
    return False


def process_watch(
    paths: Paths,
    watch: dict[str, Any],
    state: dict[str, Any],
    run_ts: str,
    work_dir: Path,
    *,
    raw_path: Path | None = None,
    pipeline: str = "curl",
    fmt_override: str | None = None,
    count_failure: bool = True,
    advance_drill: bool = False,
) -> dict[str, Any]:
    """Fetch (unless raw_path is given), normalize, compare, snapshot, and update state for one watch.

    `count_failure=False` (the ingest path) reports a failure without bumping
    consecutive_failures: the `run` that preceded the fallback already counted
    this run's failure once, and the skill defines the counter per run.

    A drill watch (`document.fetch: drill`) is not fetched: its page is built by
    scripts/drill.py — the revision already on file, or the next one when
    `advance_drill` is set — and then takes the same path as any other page.
    """
    wid = str(watch["id"])
    doc = watch.get("document") or {}
    fmt = fmt_override or str(doc.get("format") or "html")
    selector = doc.get("selector") if fmt == "html" else None
    entry = state_entry(state, wid)
    result: dict[str, Any] = {
        "id": wid,
        "counterparty": watch.get("counterparty"),
        "title": doc.get("title"),
        "document_type": doc.get("type"),
        "url": doc.get("url"),
        "pipeline": pipeline,
        "notes": [],
    }
    now = utc_now()
    # When was the text we already hold last seen unchanged? A change posted since then
    # cannot be older than this, so it bounds the earliest plausible posting date.
    prior_confirmed = entry.get("hash_confirmed_at") or (
        entry.get("last_checked") if not entry.get("consecutive_failures") and entry.get("last_hash") else None
    )
    entry["last_checked"] = now

    def fail(reason: str, *, fetch_failed: bool = False) -> dict[str, Any]:
        if count_failure:
            entry["consecutive_failures"] = int(entry.get("consecutive_failures") or 0) + 1
        result.update(
            status="failed",
            error=clean_error(reason),
            consecutive_failures=entry["consecutive_failures"],
            watch_health_alert_due=entry["consecutive_failures"] >= WATCH_HEALTH_THRESHOLD,
            # web_fetch is only the remedy for curl itself failing; a selector miss, an empty
            # extraction or a pypdf pin mismatch must not be "fixed" by re-fetching as plain text.
            fallback="web_fetch" if fetch_failed and pipeline == "curl" else None,
        )
        return result

    if fmt == "pdf":
        pin, have = pinned_pypdf(paths), normalize.pdf_version()
        if pin and have != pin:
            return fail(f"pypdf {have or 'missing'} installed but {pin} is pinned — run: pip install pypdf=={pin}")

    effective_url = str(doc.get("url"))
    charset: str | None = None
    renderer: str | None = None
    fetched_here = raw_path is None
    if raw_path is None:
        raw_path = work_dir / f"raw-{wid}"
        if is_drill(watch):
            pipeline = drill.PIPELINE
            result["pipeline"] = pipeline
            on_file: str | None = None
            if entry.get("last_snapshot"):
                try:
                    on_file = (paths.root / str(entry["last_snapshot"])).read_text(encoding="utf-8")
                except OSError:
                    on_file = None
            revision = drill.next_revision(on_file, advance=advance_drill)
            raw_path.write_text(drill.document(revision), encoding="utf-8")
            fetched = Fetched(True, effective_url=effective_url, charset="utf-8")
        elif fmt == "html" and doc.get("fetch") == "rendered":
            pipeline = "browser"
            result["pipeline"] = pipeline
            fetched = render_fetch(paths, effective_url, raw_path)
        else:
            fetched = fetch(effective_url, raw_path, work_dir / f"hdr-{wid}")
        if not fetched.ok:
            return fail(f"fetch failed: {fetched.error}", fetch_failed=True)
        effective_url, charset, renderer = fetched.effective_url or effective_url, fetched.charset, fetched.renderer
        reg_host = normalize_host(str(doc.get("url")))
        if normalize_host(effective_url) != reg_host:
            # The effective URL is server-controlled (any redirect target, query string
            # included); the work list gets a hostname at most. The full URL is in the meta.
            result["redirected_to_host"] = safe_host(effective_url)
            result["notes"].append(
                f"URL redirected to non-registered host {result['redirected_to_host']} — add it to the register "
                "so the allowlist covers it (full effective_url in the snapshot meta)"
            )

    norm_path, meta_path = work_dir / f"norm-{wid}.md", work_dir / f"meta-{wid}.json"
    err = run_normalizer(paths, raw_path, fmt, selector, charset, norm_path, meta_path)
    if err:
        if "no text extracted" in err and fmt == "html" and pipeline == "curl":
            err += " — the page is probably built by JavaScript: set document.fetch: rendered"
        return fail(err)
    text = norm_path.read_text(encoding="utf-8")
    declared_min = doc.get("min_chars")
    min_chars: int = declared_min if isinstance(declared_min, int) else MIN_TEXT_CHARS
    if fmt != "pdf" and len(text.strip()) < min_chars:
        hint = (
            "the page is probably built by JavaScript or blocked this client — set document.fetch: rendered"
            if pipeline == "curl"
            else "the page may be behind a consent wall or bot check, or document.selector is too narrow"
        )
        return fail(
            f"thin content: only {len(text.strip())} characters of text extracted (minimum {min_chars}) — {hint}; "
            "or lower document.min_chars if the document really is this short"
        )
    sidecar = json.loads(meta_path.read_text(encoding="utf-8"))
    new_hash = str(sidecar["sha256"])
    entry["consecutive_failures"] = 0

    title = str(doc.get("title") or "")
    if title and title.lower() not in text.lower():
        result["notes"].append("document.title not found in fetched text — verify it is still the same document")

    dropped = sidecar.get("dropped_region_chars")
    dropped = dropped if isinstance(dropped, int) and not isinstance(dropped, bool) else None
    if dropped_is_notable(dropped, len(text)):
        result["notes"].append(
            f"{dropped} characters of text inside the document region sit in elements the normalizer drops "
            "(aside, form, label, button, …) and are NOT monitored — verify no terms are there, or narrow "
            "document.selector"
        )

    downloads = sidecar.get("download_links")
    downloads = downloads if isinstance(downloads, int) and not isinstance(downloads, bool) else None
    if downloads_are_notable(downloads, len(text)):
        result["notes"].append(
            f"{downloads} links to downloadable files (PDF or Word) in {len(text)} characters of text — this page "
            "looks like an index of documents, not the document: a change inside a file will NOT be seen. Watch "
            "the file itself (document.format: pdf) if the terms are in it"
        )

    dated = page_last_updated(text)
    meta = {
        "url": doc.get("url"),
        "effective_url": effective_url,
        "fetched_at": now,
        "sha256": new_hash,
        "source_format": sidecar.get("source_format"),
        "charset": sidecar.get("charset"),
        "selector": sidecar.get("selector"),
        "normalizer_version": sidecar.get("normalizer_version"),
        "extractor": sidecar.get("extractor"),
        "pipeline": pipeline,
        "renderer": renderer,
        "dropped_region_chars": dropped,
        "download_links": downloads,
        "page_last_updated": dated,
        "notes": "page_last_updated is a heuristic line match" if dated else None,
    }
    result["sha256"] = new_hash  # page_last_updated stays in the meta: it is page text

    prev_hash = entry.get("last_hash")
    prev = previous_meta(paths, entry)
    if prev is not None:
        prev = {**prev, "pipeline": prev.get("pipeline") or "curl"}  # absent in an old meta means curl
    comparable = prev is None or all(prev.get(k) == meta.get(k) for k in COMPARABLE_FIELDS)
    if prev is not None and not comparable:
        result["pipeline_differs"] = {
            k: [prev.get(k), meta.get(k)] for k in COMPARABLE_FIELDS if prev.get(k) != meta.get(k)
        }

    if prev_hash == new_hash:
        result["status"] = "unchanged"
        entry["hash_confirmed_at"] = now
        return result

    # Baseline or change: write the (append-only) snapshot pair.
    snap_dir = paths.snapshots / wid
    snap_md, snap_meta = snap_dir / f"{run_ts}.md", snap_dir / f"{run_ts}.meta.json"
    if snap_md.exists() or snap_meta.exists():
        # A reused RUN_TS is an operator error, not evidence about the document: no
        # failure count, no fallback hint, and the state keeps pointing at the old snapshot.
        result.update(
            status="conflict",
            error=f"snapshot {snap_md.relative_to(paths.root)} already exists — snapshots are append-only; re-run with a fresh --run-ts",
        )
        return result
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_md.write_text(text, encoding="utf-8")
    snap_meta.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    rel_snapshot = str(snap_md.relative_to(paths.root))

    if prev_hash is None:
        result["status"] = "baseline"
    else:
        result["status"] = "pipeline_changed" if not comparable else "changed"
        result["from_hash"], result["to_hash"] = prev_hash, new_hash
        result["previous_snapshot"] = entry.get("last_snapshot")
        result["already_alerted"] = already_alerted(entry, prev_hash, new_hash)
        # Both are the monitor's own clock readings, never page text: the clock arithmetic uses them.
        result["detected_at"] = now
        result["prior_confirmed_at"] = prior_confirmed or (prev or {}).get("fetched_at")
        for ts, old_meta in snapshot_metas(paths, wid):
            if ts != run_ts and old_meta.get("sha256") == new_hash:
                result["reverted_to"] = ts
                result["notes"].append(
                    f"content reverted to snapshot {ts} — site may serve variants; recommend setting document.selector"
                )
                break
        old_text = ""
        if entry.get("last_snapshot"):
            try:
                old_text = (paths.root / str(entry["last_snapshot"])).read_text(encoding="utf-8")
            except OSError:
                result["notes"].append("previous snapshot file missing — diff is against empty text")
        diff_path = work_dir / f"diff-{wid}.md"
        # The changed headings are page text, so they go in the diff file, not the work list.
        last = str(entry.get("last_snapshot") or "(none)")
        if write_diff(diff_path, wid, run_ts, last, rel_snapshot, old_text, text) is None:
            result["notes"].append(
                "the diff could not be computed in time — the document is unusually large or repetitive; "
                "compare the two snapshots directly"
            )
        result["diff_path"] = str(diff_path)
        if old_text and len(text) < SHRINK_RATIO * len(old_text):
            result["notes"].append(
                f"text shrank from {len(old_text)} to {len(text)} characters — verify the page still serves the "
                "whole document (a moved document, a consent wall or a partial render looks like this)"
            )
        if fetched_here:
            capture_changelog(paths, doc, wid, work_dir, result)

    result["snapshot"], result["meta"] = rel_snapshot, str(snap_meta.relative_to(paths.root))
    entry["last_hash"], entry["last_snapshot"] = new_hash, rel_snapshot
    entry["hash_confirmed_at"] = now
    return result


def capture_changelog(paths: Paths, doc: dict[str, Any], wid: str, work_dir: Path, result: dict[str, Any]) -> None:
    """On a change, save the counterparty's own changelog (if registered) as posting-date evidence.

    The reviewing agent has no network access, so the evidence is collected here.
    """
    url = doc.get("change_log_url")
    if not url:
        return
    raw = work_dir / f"raw-changelog-{wid}"
    fetched = fetch(str(url), raw, work_dir / f"hdr-changelog-{wid}")
    if not fetched.ok:
        result["notes"].append("change_log_url could not be fetched — no changelog evidence for the posting date")
        return
    norm, meta = work_dir / f"changelog-{wid}.md", work_dir / f"changelog-meta-{wid}.json"
    if run_normalizer(paths, raw, "html", None, fetched.charset, norm, meta):
        result["notes"].append("change_log_url could not be normalized — no changelog evidence for the posting date")
        return
    result["changelog_path"] = str(norm)


def normalize_host(url: str) -> str:
    return (urlparse(url).hostname or "").lower().rstrip(".")


def safe_host(url: str) -> str:
    """The hostname of `url` if it is a plain hostname, else a placeholder — for the work list."""
    host = normalize_host(url)
    return host if _HOSTNAME_RE.match(host) else UNPRINTABLE_HOST


# --- register triage (Phase 0) ------------------------------------------------


def triage(
    reg: dict[str, Any], report: LintReport
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Split the register into (active watches to run, invalid watches, skipped watches).

    Lint findings are attributed by watch *index*, never by matching an id against
    the message text, so a watch called `defaults` or `watches` cannot absorb a
    register-level error and let the run proceed on a broken register.
    """
    register_level = report.register_errors()
    if register_level:
        raise SystemExit(
            "register has errors the run cannot work around:\n  " + "\n  ".join(str(e) for e in register_level)
        )
    watches = reg.get("watches") or []
    if not isinstance(watches, list):  # lint reports this as register-level; belt and braces
        raise SystemExit("register: watches must be a list")
    active: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for i, w in enumerate(watches):
        wid = w.get("id") if isinstance(w, dict) else None
        status = w.get("status") if isinstance(w, dict) else None
        # The id is only used as a label once lint has vouched for it; otherwise the index.
        label = wid if isinstance(wid, str) and ID_RE.match(wid) else f"watches[{i}]"
        errors = [str(e) for e in report.watch_errors(i)]
        if errors:
            if status in STATUSES and status != "active":
                skipped.append({"id": label, "index": i, "status": status, "errors": errors})
            else:  # active, or a status so broken it might have meant active
                invalid.append({"id": label, "index": i, "status": "invalid", "errors": errors})
        elif status == "active":
            active.append(w)
        else:
            skipped.append({"id": label, "index": i, "status": status})
    return active, invalid, skipped


def load_and_triage(paths: Paths) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Lint, then load, then triage — aborting on anything no single watch owns."""
    report = lint_report(paths.register)
    # An unparseable or structurally broken register is never loaded: triage aborts on it.
    reg = {} if report.register_errors() else load_register(paths.register)
    return triage(reg, report)


def summarize(
    results: list[dict[str, Any]], invalid: list[dict[str, Any]], skipped: list[dict[str, Any]]
) -> dict[str, int]:
    counts = {
        "checked": len(results),
        "unchanged": 0,
        "baseline": 0,
        "changed": 0,
        "pipeline_changed": 0,
        "failed": 0,
        "conflict": 0,
    }
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    counts["invalid"], counts["skipped"] = len(invalid), len(skipped)
    return counts


# --- commands -----------------------------------------------------------------


def is_drill(watch: dict[str, Any]) -> bool:
    doc = watch.get("document")
    return isinstance(doc, dict) and doc.get("fetch") == drill.FETCH_MODE


def cmd_run(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    active, invalid, skipped = load_and_triage(paths)
    advance = bool(getattr(args, "drill", False))
    if advance and not any(is_drill(w) for w in active):
        # Asking for a drill and getting an ordinary quiet run must not look like a pass.
        raise SystemExit(
            "--drill: the register has no active watch with document.fetch: drill — add one first (docs/drill.md)"
        )
    if args.only:
        wanted = set(args.only)
        unmatched = sorted(wanted - {w["id"] for w in active})
        if unmatched:
            # A typo must not look like a clean "0 checked" run.
            raise SystemExit(f"--only: not active watches in the register: {', '.join(unmatched)}")
        active = [w for w in active if w["id"] in wanted]

    run_ts = check_run_ts(args.run_ts) if args.run_ts else run_ts_now()
    work_dir = Path(args.work_dir) if args.work_dir else Path(tempfile.gettempdir()) / "terms-drift-monitor" / run_ts
    work_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(paths.state)

    out: dict[str, Any] = {"run_ts": run_ts, "work_dir": str(work_dir), "repo": repo_slug(paths.root)}
    out["pruned_alerts"], out["unprunable_alerts"], out["prune_error"] = [], [], None
    if not args.no_prune and out["repo"]:
        try:
            out["pruned_alerts"], out["unprunable_alerts"] = prune_alerts(
                state, closed_issues(out["repo"]), out["repo"]
            )
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            out["prune_error"] = clean_error(f"could not list closed issues: {e}")
    elif not args.no_prune:
        out["prune_error"] = "origin remote is not a github.com URL — alerts not pruned"

    # Fetching is waiting on other people's servers, so a few watches run at once: one site
    # that hangs to its timeout then costs the run its own minutes, not everyone's. Each
    # worker touches only its own watch's files and its own state entry; the entries are
    # created first so the state file can be written while the others are still running.
    for w in active:
        state_entry(state, str(w["id"]))
    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(FETCH_WORKERS, len(active)))) as pool:
        for result in pool.map(
            lambda w: process_watch(paths, w, state, run_ts, work_dir, advance_drill=advance and is_drill(w)), active
        ):
            results.append(result)  # in register order, whatever order they finished in
            save_state(paths.state, state)  # persist as results arrive so a crash loses little
    save_state(paths.state, state)
    out["notice_log_errors"] = add_clocks(paths, active, results)
    out.update(watches=results, invalid=invalid, skipped=skipped, summary=summarize(results, invalid, skipped))
    out["drill"] = drill_report(results) if advance else []
    out["handoff"] = write_handoff(paths, out, results) if getattr(args, "handoff", False) else None
    out["worklist_path"] = str(work_dir / "worklist.json")
    Path(out["worklist_path"]).write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def coverage_report(results: list[dict[str, Any]]) -> list[str]:
    """The checker's notes on every watch, for the run summary.

    A note such as "document.title not found" or "text here is NOT monitored" is true from
    the first baseline on, but the work list reaches a reviewer only when the document
    changes. Printed on every run, the notes are in front of whoever opens the run, from
    day one. Each is one of this file's own fixed sentences (NOTE_RES), never page text.
    """
    lines = [f"note: {r.get('id')} — {n}" for r in results for n in r.get("notes") or []]
    return ["Coverage notes (true today, whether or not the document changed):", *lines] if lines else []


def drill_report(results: list[dict[str, Any]]) -> list[str]:
    """One line per drill watch saying what the drill run did, for the run summary."""
    lines = []
    for r in results:
        if r.get("pipeline") != drill.PIPELINE:
            continue
        if r.get("status") == "changed":
            lines.append(f"drill: {r['id']} — simulated change queued; the heads-up and the review follow")
        elif r.get("status") == "baseline":
            lines.append(
                f"drill: {r['id']} — no snapshot was on file, so this run took the baseline. "
                "Run the drill once more to simulate a change"
            )
        else:
            lines.append(
                f"drill: {r['id']} — ended as {r.get('status')}, not as a change: {r.get('error') or 'see the work list'}"
            )
    return lines


def clock_inputs(paths: Paths) -> tuple[dict[str, dict[str, Any]], str | None, list[dict[str, Any]], list[str]]:
    """(watches by id, register timezone, valid logged notices, notice-log errors) — what clocks.compute needs."""
    reg = load_register(paths.register)
    tz = (reg.get("defaults") or {}).get("timezone") if isinstance(reg.get("defaults"), dict) else None
    by_id = {str(w.get("id")): w for w in reg.get("watches") or [] if isinstance(w, dict)}
    notices, errors = clocks.load_notices(paths.notice_log, set(by_id))
    return by_id, tz, notices, errors


def add_clocks(paths: Paths, active: list[dict[str, Any]], results: list[dict[str, Any]]) -> list[str]:
    """Attach the deterministic clock table (scripts/clocks.py) to every changed watch."""
    _, tz, notices, errors = clock_inputs(paths)
    by_id = {str(w["id"]): w for w in active}
    for r in results:
        if r.get("status") in CHANGE_STATUSES and r["id"] in by_id:
            r["clocks"] = clocks.compute(
                by_id[r["id"]],
                detected_at=str(r.get("detected_at")),
                prior_confirmed_at=r.get("prior_confirmed_at"),
                tz=tz,
                notices=notices,
            )
    return errors


def refresh_clocks(paths: Paths, items: list[dict[str, Any]]) -> list[str]:
    """Recompute the clock table of every queued change as of today; returns notice-log errors.

    A handoff carries the clocks as they stood at detection. A vendor notice is often
    logged AFTER the heads-up (that is what the heads-up asks for), and rights can be
    corrected in the register meanwhile — the review must date deadlines from the
    register and notice log as they are now, not as they were when the page changed.
    If the register cannot be read, the clocks computed at detection are kept.
    """
    try:
        by_id, tz, notices, errors = clock_inputs(paths)
    except (yaml.YAMLError, OSError, ValueError) as e:
        return [clean_error(f"clocks not refreshed, the register could not be read: {e}")]
    today = clocks.local_date(utc_now(), tz)
    for item in items:
        watch = by_id.get(str(item.get("id")))
        if item.get("handoff_reason") != "change" or not item.get("detected_at") or watch is None:
            continue
        prior = item.get("prior_confirmed_at")
        item["clocks"] = clocks.compute(
            watch,
            detected_at=str(item["detected_at"]),
            prior_confirmed_at=str(prior) if prior else None,
            tz=tz,
            notices=notices,
            as_of=today,
        )
    return errors


def write_handoff(paths: Paths, out: dict[str, Any], results: list[dict[str, Any]]) -> str | None:
    """Queue what needs judgment for the reviewing agent: runs/pending/<RUN_TS>.json.

    The checker runs daily with no model; the agent is only woken when this
    file exists. Queued: every change not already alerted, and a watch at the
    moment it crosses the failure threshold (once, not every day it stays
    broken). Diffs and changelog evidence are copied out of the scratch
    directory into alerts/<id>/<RUN_TS>/ so the agent finds them in the repo.
    """
    run_ts = str(out["run_ts"])
    items: list[dict[str, Any]] = []
    for r in results:
        if r.get("status") in CHANGE_STATUSES and not r.get("already_alerted"):
            item = {**r, "handoff_reason": "change"}
            dest = paths.alerts / str(r["id"]) / run_ts
            for key, name in (("diff_path", "diff.md"), ("changelog_path", "changelog.md")):
                src = Path(str(r.get(key) or ""))
                if r.get(key) and src.is_file():
                    dest.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest / name)
                    item[key] = str((dest / name).relative_to(paths.root))
            items.append(item)
        elif r.get("status") == "failed" and r.get("consecutive_failures") == WATCH_HEALTH_THRESHOLD:
            items.append({**r, "handoff_reason": "watch_health"})
    if not items:
        return None
    paths.pending.mkdir(parents=True, exist_ok=True)
    target = paths.pending / f"{run_ts}.json"
    payload = {
        "version": PENDING_VERSION,
        "run_ts": run_ts,
        "created_at": utc_now(),
        "repo": out.get("repo"),
        # A broken notice log means logged notices were NOT used for the clocks above: say so
        # where the heads-up and the reviewer will see it, not only in the scratch work list.
        "notice_log_errors": list(out.get("notice_log_errors") or []),
        "watches": items,
    }
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return str(target.relative_to(paths.root))


def read_pending(paths: Paths) -> tuple[list[str], list[dict[str, Any]]]:
    """(pending files, queued watch entries each tagged with the run that detected it), oldest first."""
    files: list[str] = []
    watches: list[dict[str, Any]] = []
    for f in sorted(paths.pending.glob("*.json")):
        if not RUN_TS_RE.match(f.stem):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("watches"), list):
            continue
        files.append(str(f.relative_to(paths.root)))
        watches.extend({**w, "detected_run_ts": f.stem} for w in data["watches"] if isinstance(w, dict))
    return files, watches


def prune_state(paths: Paths, out: dict[str, Any], *, skip: bool) -> None:
    out["pruned_alerts"], out["unprunable_alerts"], out["prune_error"] = [], [], None
    if skip:
        return
    if not out.get("repo"):
        out["prune_error"] = "origin remote is not a github.com URL — alerts not pruned"
        return
    state = load_state(paths.state)
    try:
        out["pruned_alerts"], out["unprunable_alerts"] = prune_alerts(state, closed_issues(out["repo"]), out["repo"])
    except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
        out["prune_error"] = clean_error(f"could not list closed issues: {e}")
        return
    save_state(paths.state, state)


def cmd_pending(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    """The agent's work list: everything the daily checker queued and nobody has resolved yet."""
    run_ts = check_run_ts(args.run_ts) if args.run_ts else run_ts_now()
    out: dict[str, Any] = {"run_ts": run_ts, "repo": repo_slug(paths.root)}
    prune_state(paths, out, skip=args.no_prune)
    files, watches = read_pending(paths)
    out["notice_log_errors"] = refresh_clocks(paths, watches)
    out.update(pending_files=files, watches=watches)
    out["summary"] = {
        "pending_files": len(files),
        "changes": sum(1 for w in watches if w.get("handoff_reason") == "change"),
        "watch_health": sum(1 for w in watches if w.get("handoff_reason") == "watch_health"),
    }
    return out


def cmd_resolve(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    """Remove handled handoff files so the next session does not redo them."""
    resolved, missing = [], []
    for ts in args.run_ts:
        target = paths.pending / f"{check_run_ts(ts)}.json"
        if target.is_file():
            target.unlink()
            resolved.append(ts)
        else:
            missing.append(ts)
    return {"resolved": resolved, "missing": missing}


def cmd_prune(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {"repo": repo_slug(paths.root)}
    prune_state(paths, out, skip=False)
    return out


def probe(paths: Paths, url: str, fmt: str, selector: str | None, work_dir: Path) -> dict[str, Any]:
    """Trial-fetch a URL (curl only) without touching state: can the monitor read this page?"""
    work_dir.mkdir(parents=True, exist_ok=True)
    raw = work_dir / "probe-raw"
    fetched = fetch(url, raw, work_dir / "probe-hdr")
    if not fetched.ok:
        return {"ok": False, "error": clean_error(f"fetch failed: {fetched.error}"), "chars": 0, "thin": False}
    norm, meta = work_dir / "probe-norm.md", work_dir / "probe-meta.json"
    err = run_normalizer(paths, raw, fmt, selector, fetched.charset, norm, meta)
    if err:
        # A page that fetched fine but holds no text at all is the emptiest kind of thin page
        # (a bare JavaScript shell), not a failed fetch.
        empty = fmt == "html" and "no text extracted" in err
        return {"ok": empty, "error": None if empty else clean_error(err), "chars": 0, "thin": empty}
    chars = len(norm.read_text(encoding="utf-8").strip())
    return {"ok": True, "error": None, "chars": chars, "thin": fmt != "pdf" and chars < MIN_TEXT_CHARS}


def cmd_ingest(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    run_ts = check_run_ts(args.run_ts)
    active, invalid, _skipped = load_and_triage(paths)
    watch = next((w for w in active if w["id"] == args.id), None)
    if watch is None:
        bad = next((v for v in invalid if v["id"] == args.id), None)
        raise SystemExit(f"{args.id}: {'invalid register entry' if bad else 'not an active watch'}")
    raw = Path(args.raw)
    if not raw.is_file():
        raise SystemExit(f"{raw}: not a file")
    work_dir = Path(args.work_dir) if args.work_dir else Path(tempfile.gettempdir()) / "terms-drift-monitor" / run_ts
    work_dir.mkdir(parents=True, exist_ok=True)
    state = load_state(paths.state)
    fmt = args.format or ("text" if args.pipeline == "web_fetch" else None)
    result = process_watch(
        paths,
        watch,
        state,
        run_ts,
        work_dir,
        raw_path=raw,
        pipeline=args.pipeline,
        fmt_override=fmt,
        count_failure=False,
    )
    save_state(paths.state, state)
    out = {
        "run_ts": run_ts,
        "work_dir": str(work_dir),
        "watches": [result],
        "summary": summarize([result], [], []),
    }
    (work_dir / f"ingest-{args.id}.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def cmd_record_alert(paths: Paths, args: argparse.Namespace) -> dict[str, Any]:
    """Append the alert for one queued item to its watch's open_alerts.

    The transition is read from the handoff the daily check wrote, so the only
    things the reviewer supplies are its own judgment (severity), the issue it
    filed and the deadline it settled on — and each of those is validated.
    """
    run_ts = check_run_ts(args.run_ts)
    if not ID_RE.match(args.id):
        raise SystemExit(f"{args.id!r}: not a valid watch id")
    deadline = args.conservative_deadline or None
    if deadline is not None:
        try:
            if datetime.strptime(deadline, "%Y-%m-%d").strftime("%Y-%m-%d") != deadline:
                raise ValueError
        except ValueError:
            raise SystemExit("--conservative-deadline must be a real date, YYYY-MM-DD") from None
    issue_url = args.issue_url or None
    if issue_url is not None:
        ref = issue_ref(issue_url)
        slug = repo_slug(paths.root)
        if ref is None:
            raise SystemExit(f"--issue-url {issue_url!r} is not a GitHub issue URL (html or API form)")
        if slug and ref[0] != slug.lower():
            raise SystemExit(f"--issue-url belongs to {ref[0]}, not this repository ({slug})")

    _, queued = read_pending(paths)
    item = next((w for w in queued if w.get("detected_run_ts") == run_ts and w.get("id") == args.id), None)
    if item is None:
        raise SystemExit(f"{args.id}: nothing queued for it in runs/pending/{run_ts}.json — record before `resolve`")
    health = item.get("handoff_reason") == "watch_health"
    from_hash, to_hash = (None, None) if health else (item.get("from_hash"), item.get("to_hash"))
    if not health and not (isinstance(to_hash, str) and _SHA256_RE.match(to_hash)):
        raise SystemExit(f"{args.id}: the queued item carries no valid to_hash")
    if health and args.severity != "administrative":
        raise SystemExit("a watch-health alert is always severity administrative")

    state = load_state(paths.state)
    entry = state_entry(state, args.id)
    if health:
        if any(not a.get("to_hash") for a in entry["open_alerts"] if isinstance(a, dict)):
            raise SystemExit(f"{args.id}: an open watch-health alert already exists")
    elif already_alerted(entry, from_hash, str(to_hash)):
        raise SystemExit(f"{args.id}: this from_hash → to_hash transition is already alerted")
    alert = {
        "id": f"{args.id}/{run_ts}",
        "from_hash": from_hash,
        "to_hash": to_hash,
        "severity": args.severity,
        "issue_url": issue_url,
        "conservative_deadline": deadline,
        "raised_at": utc_now(),
    }
    entry["open_alerts"].append(alert)
    save_state(paths.state, state)
    return {"run_ts": run_ts, "recorded": alert, "open_alerts": len(entry["open_alerts"])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="check every active watch")
    r.add_argument("--run-ts", help="RUN_TS to stamp this run with (default: now, YYYY-MM-DDTHHMMZ)")
    r.add_argument("--work-dir", help="scratch directory for raw/normalized/diff files")
    r.add_argument("--no-prune", action="store_true", help="skip the closed-issue alert prune")
    r.add_argument("--only", nargs="+", metavar="ID", help="restrict to these active watch ids (each must exist)")
    r.add_argument(
        "--drill",
        action="store_true",
        help="advance every drill watch (document.fetch: drill) to its next revision, simulating a change",
    )
    r.add_argument(
        "--handoff",
        action="store_true",
        help="queue changes for the reviewing agent in runs/pending/ (the daily model-free check)",
    )
    q = sub.add_parser("pending", help="list what the daily check queued for review (the agent's work list)")
    q.add_argument("--run-ts", help="RUN_TS for this review session (default: now)")
    q.add_argument("--no-prune", action="store_true", help="skip the closed-issue alert prune")
    d = sub.add_parser("resolve", help="remove handled handoff files from runs/pending/")
    d.add_argument("run_ts", nargs="+", metavar="RUN_TS")
    sub.add_parser("prune", help="move alerts whose GitHub issue is closed to closed_alerts")
    g = sub.add_parser("ingest", help="process one watch from a file fetched by other means (web_fetch fallback)")
    g.add_argument("id")
    g.add_argument("--raw", required=True, help="file holding the fetched content")
    g.add_argument("--run-ts", required=True, help="the RUN_TS of the run this belongs to")
    g.add_argument("--pipeline", default="web_fetch", choices=["web_fetch", "curl"])
    g.add_argument("--format", choices=["html", "pdf", "text"], help="default: text for web_fetch, else the register's")
    g.add_argument("--work-dir")
    a = sub.add_parser("record-alert", help="append a reviewed item's alert to its watch's open_alerts")
    a.add_argument("id")
    a.add_argument("--run-ts", required=True, help="the item's detected_run_ts (its runs/pending/ file)")
    a.add_argument("--severity", required=True, choices=SEVERITIES)
    a.add_argument(
        "--issue-url", help="html_url of the GitHub issue, if one exists already (file-alerts.yml fills it in)"
    )
    a.add_argument("--conservative-deadline", help="YYYY-MM-DD: the earliest conservative deadline in `clocks`, if any")
    args = ap.parse_args(argv)

    paths = Paths(Path(args.root).resolve())
    if args.cmd in ("pending", "resolve", "prune", "record-alert"):
        cmds = {"pending": cmd_pending, "resolve": cmd_resolve, "prune": cmd_prune, "record-alert": cmd_record_alert}
        out = cmds[args.cmd](paths, args)
        if args.cmd == "pending":
            s = out["summary"]
            print(
                f"review {out['run_ts']}: {s['pending_files']} pending file(s), {s['changes']} change(s), "
                f"{s['watch_health']} watch-health",
                file=sys.stderr,
            )
        json.dump(out, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    out = cmd_run(paths, args) if args.cmd == "run" else cmd_ingest(paths, args)
    s = out["summary"]
    print(
        f"run {out['run_ts']}: {s['checked']} checked, {s['unchanged']} unchanged, {s['baseline']} baseline, "
        f"{s['changed']} changed, {s['pipeline_changed']} pipeline-changed, {s['failed']} failed, {s['conflict']} conflict, "
        f"{s.get('invalid', 0)} invalid, {s.get('skipped', 0)} skipped",
        file=sys.stderr,
    )
    for line in out.get("drill") or []:
        print(line, file=sys.stderr)
    for line in coverage_report(out.get("watches") or []):
        print(line, file=sys.stderr)
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
