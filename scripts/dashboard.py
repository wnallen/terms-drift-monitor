#!/usr/bin/env python3
"""Build the Docket: one self-contained HTML page over everything the monitor knows.

    python3 scripts/dashboard.py                 # -> site/index.html + site/deadlines.ics
    python3 scripts/dashboard.py --open          # ...and open it in the browser
    python3 scripts/dashboard.py --demo --open   # the same page over invented data

The page is a view, never a source: it is generated from the register, the
notice log, the state file, snapshots/, alerts/ and runs/, with no model and
no network. Open deadlines, every version of every watched document with a
redline between any two, who is exposed through which agreement, a calendar
feed, and one-click links into the two issue forms.

Two properties are deliberate:

  * Deadlines come from the same code as the alerts (scripts/clocks.py) and
    from what the reviewing agent recorded. The page only counts days.
  * Snapshot text is counterparty-controlled. It is embedded as JSON data with
    every `<`, `>` and `&` escaped, rendered by the page through textContent
    only, and the page's Content-Security-Policy allows no network at all — so
    nothing a watched page says can run, load or phone home.

`deadlines.ics` is built from register fields and the monitor's own dates only.

Everything shown is a draft for attorney review.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import webbrowser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
import clocks
import difftool
import yaml
from registerlib import ROOT, load_register
from validate_register import lint_notice_log, lint_report

ASSETS = Path(__file__).resolve().parent / "dashboard"
FOOTER = "Draft for attorney review — not legal advice. Detection by the monitor is not contractual notice."
# The page is one file. Old versions keep their metadata but drop their text beyond these.
MAX_TEXTS_PER_WATCH = 8
MAX_TEXT_CHARS = 400_000
MAX_TOTAL_TEXT_CHARS = 9_000_000
MAX_NOTE_CHARS = 60_000
MAX_RUN_REPORTS = 12
# Per version; the build job has ten minutes for the whole page.
DIFF_TIMEOUT_S = 20
RENEWAL_HORIZON_DAYS = 400
CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'"
)


def _iso(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _host(url: object) -> str:
    return (urlparse(str(url or "")).hostname or "").lower()


def _read(path: Path, limit: int) -> str | None:
    # Records only: a link committed into the lane must not pull another file into the page.
    if path.is_symlink():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return None


# The page writes this URL into a javascript: bookmarklet, which the browser percent-decodes
# before running it: a "%22" would close the string it sits in. So only plain host and path
# characters pass, and anything else hides the links rather than reaching the page.
_REPO_URL = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?(?:/[A-Za-z0-9._-]+)+")


def repo_info(root: Path, override: str | None) -> dict[str, str] | None:
    """Where the issue forms and file links live. None when it cannot be told (links are then hidden)."""
    url = override
    if not url:
        server, repo = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
        if server and repo:
            url = f"{server}/{repo}"
        else:
            slug = check.repo_slug(root)
            url = f"https://github.com/{slug}" if slug else None
    url = (url or "").rstrip("/")
    if not _REPO_URL.fullmatch(url):
        return None
    return {"url": url, "branch": os.environ.get("DASHBOARD_BRANCH") or "HEAD"}


def change_stats(old: str, new: str) -> dict[str, Any] | None:
    """Size of a change in words, and the headings it sits under. Line-based and deterministic.

    None when the two texts are too large or repetitive to diff in time: the page still
    builds, and that version simply shows its word count instead.
    """
    parts = difftool.bounded(old, new, timeout=DIFF_TIMEOUT_S)
    if parts is None:
        return None
    added = removed = 0
    for line in str(parts["body"]).splitlines():
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added += len(line[1:].split())
        elif line.startswith("-"):
            removed += len(line[1:].split())
    return {"added": added, "removed": removed, "sections": [str(h) for h in parts["headings"]][:12]}


def hygiene(watch: dict[str, Any], entry: dict[str, Any], today: date) -> list[dict[str, str]]:
    """Places where the register is too thin for an alert on this document to be useful."""
    out: list[dict[str, str]] = []

    def add(level: str, msg: str) -> None:
        out.append({"level": level, "msg": msg})

    doc = watch.get("document") or {}
    incs = [i for i in watch.get("incorporated_by") or [] if isinstance(i, dict)]
    rights = {k: v for k, v in (watch.get("rights") or {}).items() if isinstance(v, dict)}
    if watch.get("status") == "paused":
        add("info", "Paused: this document is not being checked.")
    if not incs:
        add("warn", "No executed agreement is recorded as incorporating this document, so exposure is unknown.")
    if not rights:
        add("warn", "No notice or objection right is recorded, so no deadline can be computed for a change.")
    for name, r in rights.items():
        label = name.replace("_", " ")
        if not isinstance(r.get("window_days"), int):
            add("warn", f"The {label} right has no window in days, so it produces no deadline.")
        if r.get("runs_from") == "notice" and r.get("method") in ("none", "posting_only"):
            add(
                "warn",
                f"The {label} window runs from notice, but the recorded notice method is "
                f"“{str(r.get('method')).replace('_', ' ')}”. Check which the contract says.",
            )
        if not r.get("clause"):
            add("info", f"The {label} right has no clause reference.")
    if doc.get("type") == "subprocessor_list" and rights and "subprocessor_objection" not in rights:
        add("info", "A subprocessor list with no subprocessor objection right recorded.")
    for inc in incs:
        name = inc.get("agreement") or "an agreement"
        if not inc.get("owner"):
            add("info", f"{name} has no owner to name in alerts.")
        renewal = clocks._as_date(inc.get("renewal_date"))
        if renewal and renewal < today:
            add("warn", f"{name} shows a renewal date in the past ({renewal.isoformat()}). Update the register.")
    if watch.get("status") == "active" and not entry.get("last_hash"):
        add("info", "No baseline yet: the first daily check will record one.")
    return out


def dropped_text_hygiene(
    metas: list[tuple[str, dict[str, Any]]], versions: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """Warn when the current version holds a lot of text the normalizer dropped inside the document region."""
    if not metas or not versions:
        return []
    dropped = metas[-1][1].get("dropped_region_chars")
    # ~6 characters a word: close enough to decide whether the dropped share is worth a line.
    if not check.dropped_is_notable(dropped, int(versions[-1].get("words") or 0) * 6):
        return []
    return [
        {
            "level": "warn",
            "msg": f"{dropped} characters of text inside the document region sit in elements that are not "
            "monitored (aside, form, label, button…). Check that no terms are there, or narrow the selector.",
        }
    ]


def index_page_hygiene(metas: list[tuple[str, dict[str, Any]]], versions: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Warn when the current version is mostly links to files: the terms are in the downloads, not on the page."""
    if not metas or not versions:
        return []
    links = metas[-1][1].get("download_links")
    if not check.downloads_are_notable(links, int(versions[-1].get("words") or 0) * 6):
        return []
    return [
        {
            "level": "warn",
            "msg": f"This page holds {links} links to downloadable files (PDF or Word) and little text of its own: "
            "it looks like an index of documents. A change inside a file is not seen. Watch the file itself.",
        }
    ]


def collect(root: Path, *, repo_url: str | None = None, demo: bool = False, embed: bool = False) -> dict[str, Any]:
    """Everything the page shows, as one JSON-serialisable object."""
    paths = check.Paths(root)
    lint_errors: list[str] = []
    lint_warnings: list[str] = []
    try:
        reg = load_register(paths.register)
        report = lint_report(paths.register)
        lint_errors = [str(e) for e in report.errors] + lint_notice_log(paths.register)
        # The invented dataset lives on `.example` hosts by design; the warning is for real registers.
        lint_warnings = [str(w) for w in report.warnings if not (demo and "placeholder address" in str(w))]
    except (yaml.YAMLError, OSError, ValueError) as e:
        reg = {}
        lint_errors = [f"register/watch-register.yaml cannot be read: {str(e).splitlines()[0]}"]
    defaults = reg.get("defaults") if isinstance(reg.get("defaults"), dict) else {}
    tz = str((defaults or {}).get("timezone") or "UTC")
    now = datetime.now(timezone.utc)
    today = clocks.local_date(now.isoformat(), tz) or now.date()
    try:
        state = check.load_state(paths.state)
    except (OSError, ValueError):
        state = {}
        lint_errors.append("register/watch-state.json cannot be read")
    watches_raw = [w for w in reg.get("watches") or [] if isinstance(w, dict) and isinstance(w.get("id"), str)]
    by_id = {w["id"]: w for w in watches_raw}
    notices, _ = clocks.load_notices(paths.notice_log, set(by_id))
    _, pending_items = check.read_pending(paths)
    check.refresh_clocks(paths, pending_items)

    # The repository whose issues an alert may link to: the one the page itself links to.
    where = repo_info(root, repo_url)
    slug = urlparse(where["url"]).path.strip("/").lower() if where else None
    texts: list[str] = []
    text_index: dict[str, int] = {}
    budget = MAX_TOTAL_TEXT_CHARS
    watches: list[dict[str, Any]] = []
    for w in watches_raw:
        wid = w["id"]
        doc: dict[str, Any] = w["document"] if isinstance(w.get("document"), dict) else {}
        entry: dict[str, Any] = state[wid] if isinstance(state.get(wid), dict) else {}
        alerts: list[dict[str, Any]] = []
        for key, is_open in (("open_alerts", True), ("closed_alerts", False)):
            for a in entry.get(key) or []:
                if not isinstance(a, dict):
                    continue
                aid = str(a.get("id") or "")
                shown = check.alert_display(a, slug)
                ts = aid.split("/", 1)[1] if "/" in aid else ""
                alerts.append(
                    {
                        "id": aid,
                        "ts": ts,
                        "open": is_open,
                        "severity": shown["severity"],
                        "issue_url": shown["issue_url"],
                        "deadline": shown["conservative_deadline"],
                        "raised_at": a.get("raised_at"),
                        "closed_at": a.get("closed_at"),
                        "from_hash": a.get("from_hash"),
                        "to_hash": a.get("to_hash"),
                        "health": not a.get("to_hash"),
                    }
                )

        metas = check.snapshot_metas(paths, wid) if check.ID_RE.match(wid) else []
        versions: list[dict[str, Any]] = []
        prev_text: str | None = None
        prev_meta: dict[str, Any] | None = None
        keep_from = max(0, len(metas) - MAX_TEXTS_PER_WATCH)
        for i, (ts, meta) in enumerate(metas):
            text = _read(paths.snapshots / wid / f"{ts}.md", MAX_TEXT_CHARS) or ""
            sha = str(meta.get("sha256") or hashlib.sha256(text.encode("utf-8")).hexdigest())
            v: dict[str, Any] = {
                "ts": ts,
                "fetched_at": meta.get("fetched_at"),
                "date": (clocks.local_date(str(meta.get("fetched_at") or ""), tz) or today).isoformat(),
                "sha": sha,
                "words": len(text.split()),
                "pipeline": meta.get("pipeline") or "curl",
                "page_date": meta.get("page_last_updated"),
                "moved_to": (
                    _host(meta.get("effective_url"))
                    if _host(meta.get("effective_url")) not in ("", _host(meta.get("url")))
                    else None
                ),
                "text": None,
                "kind": "baseline",
                "change": None,
                "alert": None,
                "analysis": None,
                "has_diff": False,
                "clocks": [],
            }
            if i >= keep_from and text and len(text) <= budget:
                if sha not in text_index:
                    text_index[sha] = len(texts)
                    texts.append(text)
                    budget -= len(text)
                v["text"] = text_index[sha]
            if prev_text is not None and prev_meta is not None:
                same = all(
                    (prev_meta.get(k) or ("curl" if k == "pipeline" else None))
                    == (meta.get(k) or ("curl" if k == "pipeline" else None))
                    for k in check.COMPARABLE_FIELDS
                )
                v["kind"] = "changed" if same else "pipeline_changed"
                v["change"] = change_stats(prev_text, text)
                alert_dir = paths.alerts / wid / ts
                v["has_diff"] = (alert_dir / "diff.md").is_file()
                v["analysis"] = _read(alert_dir / "analysis.md", MAX_NOTE_CHARS)
                found = next((a for a in alerts if a["ts"] == ts and not a["health"]), None)
                if found is None:
                    found = next((a for a in alerts if a["to_hash"] == sha and not a["health"]), None)
                v["alert"] = found["id"] if found else None
                # What each recorded right allows, dated from this change. With no earlier check
                # passed in, only the notice-based and latest-plausible dates are meaningful here;
                # the conservative date of record is the one on the alert.
                v["clocks"] = clocks.compute(
                    w,
                    detected_at=str(meta.get("fetched_at") or ""),
                    prior_confirmed_at=None,
                    tz=tz,
                    notices=notices,
                    as_of=today,
                )
            versions.append(v)
            prev_text, prev_meta = text, meta

        rights = [
            {
                "name": str(name),
                "required": r.get("required"),
                "method": r.get("method"),
                "clause": r.get("clause"),
                "window_days": r.get("window_days") if isinstance(r.get("window_days"), int) else None,
                "runs_from": r.get("runs_from"),
                "remedy": r.get("remedy"),
            }
            for name, r in (w.get("rights") or {}).items()
            if isinstance(r, dict)
        ]
        open_keys = {(a["from_hash"], a["to_hash"]) for a in alerts}
        watches.append(
            {
                "id": wid,
                "status": w.get("status"),
                "counterparty": w.get("counterparty"),
                "title": doc.get("title"),
                "type": doc.get("type"),
                "url": doc.get("url") if str(doc.get("url") or "").startswith("https://") else None,
                "host": _host(doc.get("url")),
                "format": doc.get("format") or "html",
                "fetch": doc.get("fetch") or "static",
                "selector": doc.get("selector"),
                "selector_hint": doc.get("selector_hint"),
                "change_log_url": (
                    doc.get("change_log_url") if str(doc.get("change_log_url") or "").startswith("https://") else None
                ),
                "notes": w.get("notes"),
                "incorporated_by": [
                    {
                        "agreement": i.get("agreement"),
                        "executed": _iso(i.get("executed")),
                        "our_side": i.get("our_side"),
                        "clause": i.get("incorporation_clause"),
                        "renewal": _iso(i.get("renewal_date")),
                        "owner": i.get("owner"),
                    }
                    for i in w.get("incorporated_by") or []
                    if isinstance(i, dict)
                ],
                "rights": rights,
                "state": {
                    "last_checked": entry.get("last_checked"),
                    "confirmed_at": entry.get("hash_confirmed_at"),
                    "failures": int(entry.get("consecutive_failures") or 0),
                    "hash": entry.get("last_hash"),
                },
                "versions": versions,
                "alerts": alerts,
                "notices": [
                    {
                        "received": n["received"].isoformat(),
                        "channel": n.get("channel"),
                        "summary": n.get("summary"),
                        "logged_by": n.get("logged_by"),
                    }
                    for n in notices
                    if n.get("watch") == wid
                ],
                "pending": [
                    {
                        "ts": p.get("detected_run_ts"),
                        "reason": p.get("handoff_reason"),
                        "status": p.get("status"),
                        "error": p.get("error"),
                        "failures": p.get("consecutive_failures"),
                        "clocks": p.get("clocks") or [],
                    }
                    for p in pending_items
                    if p.get("id") == wid and (p.get("from_hash"), p.get("to_hash")) not in open_keys
                ],
                "hygiene": [
                    *hygiene(w, entry, today),
                    *dropped_text_hygiene(metas, versions),
                    *index_page_hygiene(metas, versions),
                ],
            }
        )

    runs = []
    for p in sorted((root / "runs").glob("*.md"), reverse=True)[:MAX_RUN_REPORTS]:
        if check.RUN_TS_RE.match(p.stem):
            runs.append({"ts": p.stem, "text": _read(p, MAX_NOTE_CHARS) or ""})
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tz": tz,
        "demo": demo,
        "embed": embed,
        "repo": repo_info(root, repo_url),
        "footer": FOOTER,
        "lint": {"errors": lint_errors, "warnings": lint_warnings},
        "watches": watches,
        "texts": texts,
        "runs": runs,
    }


# --- calendar feed ---------------------------------------------------------------


def _ics_escape(text: object) -> str:
    """RFC 5545 TEXT: one logical line per input line, with `\\`, `;` and `,` escaped."""
    return "\\n".join(
        " ".join(part.split()).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
        for part in str(text or "").split("\n")
    )


def _ics_fold(line: str) -> list[str]:
    """RFC 5545: lines are at most 75 octets; continuation lines start with a space."""
    raw = line.encode("utf-8")
    out: list[str] = []
    while len(raw) > 75:
        cut = 75 if not out else 74
        while cut > 0 and (raw[cut] & 0xC0) == 0x80:  # never split a UTF-8 sequence
            cut -= 1
        out.append(("" if not out else " ") + raw[:cut].decode("utf-8"))
        raw = raw[cut:]
    out.append(("" if not out else " ") + raw.decode("utf-8"))
    return out


def calendar_events(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Dated things worth a calendar entry: open deadlines (both readings) and renewals."""
    events: list[dict[str, Any]] = []
    today = date.fromisoformat(data["generated_at"][:10])
    for w in data["watches"]:
        if w["status"] not in ("active", "paused"):
            continue
        name = f"{w['counterparty']} — {w['title']}"
        people = sorted({i["owner"] for i in w["incorporated_by"] if i.get("owner")})
        base = [
            f"Document: {w['url'] or ''}",
            *(f"Incorporated by: {i['agreement']}" for i in w["incorporated_by"]),
            *([f"Owner: {', '.join(people)}"] if people else []),
        ]

        def rights_lines(clock_table: list[dict[str, Any]]) -> list[str]:
            return [
                f"{str(c['right']).replace('_', ' ')} ({c.get('clause') or 'no clause recorded'}): "
                f"{c['window_days']} days from {c['runs_from']}. Remedy: {c.get('remedy') or 'none recorded'}"
                for c in clock_table
            ]

        for a in w["alerts"]:
            if not a["open"] or a["health"]:
                continue
            version = next((v for v in w["versions"] if v["alert"] == a["id"]), None)
            table = version["clocks"] if version else []
            desc = [*base, *rights_lines(table), *([f"Alert: {a['issue_url']}"] if a["issue_url"] else [])]
            if a["deadline"]:
                events.append(
                    {
                        "key": f"alert:{a['id']}",
                        "date": a["deadline"],
                        "summary": f"ACT BY (conservative): {name} [{a['severity']}]",
                        "description": desc,
                        "alarms": [7, 2],
                    }
                )
            latest = sorted({c["latest_deadline"] for c in table if c.get("latest_deadline")})
            if latest and latest[-1] != a["deadline"]:
                events.append(
                    {
                        "key": f"alert-latest:{a['id']}",
                        "date": latest[-1],
                        "summary": f"Latest plausible deadline: {name}",
                        "description": desc,
                        "alarms": [],
                    }
                )
        for p in w["pending"]:
            dated = sorted(c["conservative_deadline"] for c in p["clocks"] if c.get("conservative_deadline"))
            if p["reason"] == "change" and dated:
                events.append(
                    {
                        "key": f"pending:{w['id']}/{p['ts']}",
                        "date": dated[0],
                        "summary": f"ACT BY (unclassified change): {name}",
                        "description": [*base, *rights_lines(p["clocks"]), "Not yet reviewed: it may be cosmetic."],
                        "alarms": [7, 2],
                    }
                )
        for i in w["incorporated_by"]:
            with contextlib.suppress(ValueError, TypeError):
                renewal = date.fromisoformat(i["renewal"])
                if today <= renewal <= today + timedelta(days=RENEWAL_HORIZON_DAYS):
                    events.append(
                        {
                            "key": f"renewal:{i['agreement']}:{i['renewal']}",
                            "date": i["renewal"],
                            "summary": f"Renewal: {i['agreement']} ({w['counterparty']})",
                            "description": [
                                f"Owner: {i.get('owner') or 'none recorded'}",
                                "A renewal is leverage: raise open amendment questions before it.",
                            ],
                            "alarms": [60],
                        }
                    )
    unique = {e["key"]: e for e in reversed(events)}
    return sorted(unique.values(), key=lambda e: (e["date"], e["summary"]))


def build_ics(data: dict[str, Any]) -> str:
    stamp = data["generated_at"].replace("-", "").replace(":", "")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Terms Drift Monitor//Docket//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Terms Drift Monitor deadlines",
        "X-PUBLISHED-TTL:PT6H",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
    ]
    for e in calendar_events(data):
        start = date.fromisoformat(e["date"])
        uid = hashlib.sha1(e["key"].encode("utf-8")).hexdigest()[:24]
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}@terms-drift-monitor",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(start + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{_ics_escape(e['summary'])}",
            f"DESCRIPTION:{_ics_escape(chr(10).join([*e['description'], '', FOOTER]))}",
            "TRANSP:TRANSPARENT",
        ]
        for days in e["alarms"]:
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_ics_escape(e['summary'])}",
                f"TRIGGER:-P{days}D",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(part for line in lines for part in _ics_fold(line)) + "\r\n"


# --- page ------------------------------------------------------------------------


def embed_json(data: dict[str, Any]) -> str:
    """JSON that is inert inside a <script> element whatever the strings contain."""
    return (
        json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )


def render(data: dict[str, Any]) -> str:
    css = (ASSETS / "app.css").read_text(encoding="utf-8")
    js = (ASSETS / "app.js").read_text(encoding="utf-8")
    body = (ASSETS / "body.html").read_text(encoding="utf-8")
    payload = {**data, "ics": build_ics(data)}
    parts = [
        "<title>Terms Drift Docket</title>",
        '<meta name="claude:viewport-fit-sides" content="cover">',
        f"<style>\n{css}\n</style>",
        body,
        f'<script type="application/json" id="docket-data">{embed_json(payload)}</script>',
        f"<script>\n{js}\n</script>",
    ]
    if data.get("embed"):
        # A fragment for hosts that supply their own document skeleton and policy.
        return "\n".join(parts) + "\n"
    head = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">',
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">',
        '<meta name="referrer" content="no-referrer">',
        '<meta name="robots" content="noindex, nofollow">',
        *parts[:3],
        "</head>",
        "<body>",
        *parts[3:],
        "</body>",
        "</html>",
    ]
    return "\n".join(head) + "\n"


def summary_markdown(data: dict[str, Any]) -> str:
    """A few lines for the workflow summary: enough to see the build is sane without opening it."""
    active = [w for w in data["watches"] if w["status"] == "active"]
    open_alerts = [(w, a) for w in data["watches"] for a in w["alerts"] if a["open"]]
    pending = sum(len(w["pending"]) for w in data["watches"])
    failing = [w for w in active if w["state"]["failures"]]
    lines = [
        "### Terms Drift Docket",
        "",
        f"- Watching **{len(active)}** documents; **{len(open_alerts)}** open alerts; **{pending}** awaiting review; "
        f"**{len(failing)}** unreadable.",
    ]
    for w, a in sorted(open_alerts, key=lambda x: x[1]["deadline"] or "9999"):
        lines.append(f"- `{a['severity']}` {w['counterparty']} — {w['title']}: act by {a['deadline'] or 'no deadline'}")
    if data["lint"]["errors"]:
        lines.append(f"- Register errors: {len(data['lint']['errors'])}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help="repository root to read (default: this repository)")
    ap.add_argument("--out", default=None, help="output directory (default: <root>/site)")
    ap.add_argument("--repo-url", default=None, help="https URL of the repository, for the form and file links")
    ap.add_argument("--demo", action="store_true", help="build over an invented dataset instead of this repository")
    ap.add_argument("--fragment", action="store_true", help="emit a headless fragment for a host with its own skeleton")
    ap.add_argument("--open", action="store_true", help="open the page in the default browser")
    ap.add_argument("--summary", action="store_true", help="print a Markdown summary on stdout")
    args = ap.parse_args(argv)

    out = Path(args.out).resolve() if args.out else Path(args.root).resolve() / "site"
    with tempfile.TemporaryDirectory() as tmp:
        if args.demo:
            import demo

            root = demo.build(Path(tmp) / "demo")
            repo_url = args.repo_url or demo.DEMO_REPO
        else:
            root, repo_url = Path(args.root).resolve(), args.repo_url
        data = collect(root, repo_url=repo_url, demo=args.demo, embed=args.fragment)
    out.mkdir(parents=True, exist_ok=True)
    page = out / "index.html"
    page.write_text(render(data), encoding="utf-8")
    (out / "deadlines.ics").write_text(build_ics(data), encoding="utf-8", newline="")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    if args.summary:
        print(summary_markdown(data))
    print(f"wrote {page} ({page.stat().st_size // 1024} KB) and deadlines.ics", file=sys.stderr)
    if args.open:
        webbrowser.open(page.as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
