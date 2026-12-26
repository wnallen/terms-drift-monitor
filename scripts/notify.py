#!/usr/bin/env python3
"""Send Terms Drift Monitor notifications to Slack and/or email.

Three messages, all plain and short enough to read on a phone:

  detected FILE   A heads-up the moment the daily check sees a change, built
                  from runs/pending/<RUN_TS>.json: which document, which
                  agreements, and the deadline arithmetic. Sent BEFORE any
                  model has looked at it, so it says "unclassified".
  issue           A classified alert, from an
                  `amendment-alert` issue (ISSUE_TITLE / ISSUE_URL / ISSUE_LABELS).
  digest          Weekly proof of life: what is watched, what is failing, what
                  is open and when it is due.

Channels are switched on by environment (GitHub Actions secrets):
  SLACK_WEBHOOK_URL                           Slack incoming webhook
  SMTP_HOST, SMTP_PORT (587), SMTP_USERNAME,  email over STARTTLS
  SMTP_PASSWORD, ALERT_EMAIL_FROM, ALERT_EMAIL_TO (comma-separated)
  DASHBOARD_URL (optional)                    where the Docket page is published; linked
                                              from the heads-up and the digest
  DOCKET_DRIVE (optional)                     set when the Docket is delivered to a firm
                                              drive instead (scripts/deliver.py): the
                                              messages then point at the synced copy
With neither configured (or with --dry-run) the message is printed instead.

Messages are built from the register and the monitor's own records. Text
from a counterparty page is never included: at most a link to the diff.

Every notification is a draft for attorney review, not legal advice.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import smtplib
import ssl
import sys
import urllib.request
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
from registerlib import ROOT, load_register

RUN_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{4}Z$")
FOOTER = "Draft for attorney review — not legal advice. Detection by the monitor is not contractual notice."


def repo_url() -> str | None:
    server, repo = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
    return f"{server}/{repo}" if server and repo else None


def branch() -> str:
    return os.environ.get("GITHUB_REF_NAME") or "main"


def link(rel: str | None) -> str | None:
    base = repo_url()
    return f"{base}/blob/{branch()}/{rel}" if base and rel else None


def docket_lines() -> list[str]:
    """A pointer to the Docket: its address when published (DASHBOARD_URL), else the synced copy when
    it is delivered to a firm drive (DOCKET_DRIVE). A synced file has no address everyone shares."""
    url = (os.environ.get("DASHBOARD_URL") or "").strip()
    if url.startswith("https://"):
        return [f"Docket (deadlines, redlines, calendar): {url}"]
    if (os.environ.get("DOCKET_DRIVE") or "").strip():
        return ["Docket (deadlines, redlines, calendar): open your synced Docket.html — it refreshes within minutes."]
    return []


def watches_by_id(root: Path) -> dict[str, dict[str, Any]]:
    reg = load_register(root / "register" / "watch-register.yaml")
    return {str(w.get("id")): w for w in reg.get("watches") or [] if isinstance(w, dict)}


def clock_lines(clocks: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for c in clocks:
        name = str(c.get("right", "")).replace("_", " ")
        clause = f" ({c['clause']})" if c.get("clause") else ""
        cons, latest, left = c.get("conservative_deadline"), c.get("latest_deadline"), c.get("days_to_conservative")
        if cons:
            when = f"act by {cons}"
            if isinstance(left, int):
                when += (
                    f" ({left} days left)" if left >= 0 else f" (PASSED {-left} days ago on the conservative reading)"
                )
            if latest and latest != cons:
                when += f"; latest plausible {latest}"
        else:
            when = f"conservative deadline unknown; latest plausible {latest}"
        lines.append(f"• {name}{clause}: {c.get('window_days')} days from {c.get('runs_from')} — {when}")
        if c.get("runs_from") == "notice" and "notice logged" not in str(c.get("basis")):
            lines.append(
                "    No vendor notice is logged. Check your inbox/portal, then log it with the “Log a vendor notice” form."
            )
    return lines


def build_detected(root: Path, pending: dict[str, Any]) -> tuple[str, list[str]]:
    watches = watches_by_id(root)
    items = [w for w in pending.get("watches") or [] if isinstance(w, dict)]
    queued = [w for w in items if w.get("handoff_reason") == "change"]
    # A snapshot taken a different way from the one before it (a monitor upgrade, a new selector,
    # a browser update) differs for that reason alone until someone has read both. Said as a
    # change, with deadlines, it sends people to a vendor page where nothing moved.
    changes = [w for w in queued if w.get("status") != "pipeline_changed"]
    rebased = [w for w in queued if w.get("status") == "pipeline_changed"]
    health = [w for w in items if w.get("handoff_reason") == "watch_health"]
    lines: list[str] = []
    for item in changes:
        w = watches.get(str(item.get("id")), {})
        doc = w.get("document") or {}
        lines.append(f"CHANGE DETECTED — {w.get('counterparty', item.get('id'))}: {doc.get('title', '')}")
        lines.append(f"Document: {doc.get('url', '')}")
        for inc in w.get("incorporated_by") or []:
            if isinstance(inc, dict):
                renewal = f", renews {inc['renewal_date']}" if inc.get("renewal_date") else ""
                lines.append(
                    f"Incorporated by: {inc.get('agreement')} (owner: {inc.get('owner') or 'none recorded'}{renewal})"
                )
        clocks = [c for c in item.get("clocks") or [] if isinstance(c, dict)]
        if clocks:
            lines.append("Clocks recorded for this document (which one applies depends on what changed):")
            lines.extend(clock_lines(clocks))
        else:
            lines.append("No notice/objection rights are recorded for this document — check the incorporation clause.")
        diff = link(item.get("diff_path"))
        if diff:
            lines.append(f"What changed (line-by-line): {diff}")
        lines.append(
            "Not yet classified: it may be cosmetic. If the review finds something to act on, an alert with "
            "severity and next steps follows as a GitHub issue. If it does not, nothing more is sent: the "
            "reason is in the run report under runs/."
        )
        lines.append("")
    for item in rebased:
        w = watches.get(str(item.get("id")), {})
        doc = w.get("document") or {}
        differs = item.get("pipeline_differs")
        how = ", ".join(k for k in check.COMPARABLE_FIELDS if isinstance(differs, dict) and k in differs)
        lines.append(
            f"RE-READ, PROBABLY NOT A CHANGE — {w.get('counterparty', item.get('id'))}: {doc.get('title', '')}"
        )
        lines.append(
            f"The monitor now reads this page differently ({how or 'its own settings changed'}), so its stored "
            "copy was taken again. That alone makes the copy differ: nothing says the vendor changed the document."
        )
        diff = link(item.get("diff_path"))
        if diff:
            lines.append(f"Old copy against new: {diff}")
        lines.append(
            "The review compares the two. An alert follows as a GitHub issue only if the terms themselves moved; "
            "no deadline runs from this message."
        )
        lines.append("")
    for item in health:
        w = watches.get(str(item.get("id")), {})
        doc = w.get("document") or {}
        lines.append(f"CANNOT READ — {w.get('counterparty', item.get('id'))}: {doc.get('title', '')}")
        # The error string comes from the job that fetched the page (curl, the browser, the
        # parser) and can echo what a server sent, so it stays in the repository: say where.
        where = link(f"runs/pending/{item['detected_run_ts']}.json") if item.get("detected_run_ts") else None
        lines.append(
            f"{item.get('consecutive_failures')} checks in a row failed."
            + (f" Reason recorded in: {where}" if where else " The reason is recorded in runs/pending/.")
        )
        lines.append(
            f"Until fixed this document is NOT being monitored. A terms page that moved is itself worth a look: {doc.get('url', '')}"
        )
        lines.append("")
    log_errors = [str(e) for e in pending.get("notice_log_errors") or []]
    if log_errors:
        lines.append(
            "WARNING — register/notice-log.yaml has errors, so the entries below were NOT used for the deadlines above. Fix the file:"
        )
        lines.extend(f"• {e}" for e in log_errors)
        lines.append("")
    if items:
        lines.extend(docket_lines())
    subject_bits = []
    if changes:
        subject_bits.append(f"{len(changes)} change{'s' if len(changes) != 1 else ''} detected")
    if rebased:
        subject_bits.append(
            f"{len(rebased)} document{'s' if len(rebased) != 1 else ''} re-read after a change to the monitor"
        )
    if health:
        subject_bits.append(f"{len(health)} document{'s' if len(health) != 1 else ''} unreadable")
    return "Terms Drift Monitor: " + ", ".join(subject_bits or ["nothing to report"]), lines


def build_issue() -> tuple[str, list[str]]:
    title = " ".join(os.environ.get("ISSUE_TITLE", "").split())[:300]
    labels = [x for x in os.environ.get("ISSUE_LABELS", "").split(",") if x and x != "amendment-alert"]
    lines = [
        title,
        f"Severity/labels: {', '.join(labels) or 'none'}",
        f"Analysis, exposure, deadlines and next steps: {os.environ.get('ISSUE_URL', '')}",
    ]
    return f"Amendment alert: {title}", lines


_STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _count(value: object) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 100_000 else "several"


def build_digest(root: Path, today: date | None = None) -> tuple[str, list[str]]:
    today = today or datetime.now(timezone.utc).date()
    watches = watches_by_id(root)
    state_path = root / "register" / "watch-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8") or "{}") if state_path.exists() else {}
    active = {wid: w for wid, w in watches.items() if w.get("status") == "active"}
    checked = sorted(
        str(state[wid]["last_checked"])
        for wid in active
        if isinstance(state.get(wid), dict) and _STAMP_RE.fullmatch(str(state[wid].get("last_checked") or ""))
    )
    failing = [
        (wid, state[wid])
        for wid in active
        if isinstance(state.get(wid), dict) and state[wid].get("consecutive_failures")
    ]
    never = [wid for wid in active if not (isinstance(state.get(wid), dict) and state[wid].get("last_hash"))]
    open_alerts: list[tuple[str, dict[str, Any]]] = []
    for wid, entry in state.items():
        if isinstance(entry, dict):
            open_alerts.extend((wid, a) for a in entry.get("open_alerts") or [] if isinstance(a, dict))
    pending = sorted((root / "runs" / "pending").glob("*.json"))

    lines = [
        f"Watching {len(active)} document{'s' if len(active) != 1 else ''}. Oldest last check: {checked[0] if checked else 'never'}."
    ]
    if open_alerts:
        lines.append(f"Open alerts ({len(open_alerts)}), soonest deadline first:")
        # The state file is in the reviewing agent's write lane: show only values that are what
        # they claim to be (check.alert_display), never free text that reads like a deadline.
        slug = (os.environ.get("GITHUB_REPOSITORY") or check.repo_slug(root) or "").lower() or None
        shown = [(wid, check.alert_display(a, slug)) for wid, a in open_alerts]
        for wid, a in sorted(shown, key=lambda x: str(x[1]["conservative_deadline"] or "9999")):
            w = watches.get(wid, {})
            due = a["conservative_deadline"]
            left = ""
            with contextlib.suppress(ValueError):
                if due:
                    n = (date.fromisoformat(str(due)[:10]) - today).days
                    left = f" ({n} days)" if n >= 0 else f" (PASSED {-n} days ago on the conservative reading)"
            lines.append(
                f"• {w.get('counterparty', wid)} — {(w.get('document') or {}).get('title', '')}: [{a['severity'] or 'unclassified'}] due {due or 'no deadline'}{left} {a['issue_url'] or ''}".rstrip()
            )
    else:
        lines.append("No open alerts.")
    if pending:
        lines.append(f"Awaiting review: {len(pending)} detected change set(s) not yet classified.")
    if failing:
        lines.append("NOT being monitored (fetch failing):")
        lines.extend(
            f"• {(watches[wid].get('document') or {}).get('title', wid)}: {_count(e.get('consecutive_failures'))} failed checks in a row"
            for wid, e in failing
        )
    if never:
        lines.append(f"No baseline yet: {', '.join(never)}")
    lines.extend(docket_lines())
    subject = f"Terms Drift Monitor weekly: {len(open_alerts)} open, {len(failing)} failing, {len(active)} watched"
    return subject, lines


# --- delivery -----------------------------------------------------------------


def slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_slack(url: str, subject: str, lines: list[str]) -> None:
    body = f"*{slack_escape(subject)}*\n" + "\n".join(slack_escape(x) for x in lines) + f"\n_{FOOTER}_"
    req = urllib.request.Request(
        url, data=json.dumps({"text": body[:39000]}).encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp.read()


def send_email(subject: str, lines: list[str]) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ["ALERT_EMAIL_FROM"]
    msg["To"] = ", ".join(a.strip() for a in os.environ["ALERT_EMAIL_TO"].split(",") if a.strip())
    msg.set_content("\n".join(lines) + f"\n\n{FOOTER}\n")
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT") or 587), timeout=30) as smtp:
        # smtplib's default STARTTLS context verifies nothing; the login below must not go to an impostor.
        smtp.starttls(context=ssl.create_default_context())
        if os.environ.get("SMTP_USERNAME"):
            smtp.login(os.environ["SMTP_USERNAME"], os.environ.get("SMTP_PASSWORD", ""))
        smtp.send_message(msg)


def deliver(subject: str, lines: list[str], dry_run: bool) -> int:
    slack = os.environ.get("SLACK_WEBHOOK_URL")
    email = all(os.environ.get(k) for k in ("SMTP_HOST", "ALERT_EMAIL_FROM", "ALERT_EMAIL_TO"))
    if dry_run or not (slack or email):
        print(subject + "\n" + "\n".join(lines) + f"\n\n{FOOTER}")
        if not dry_run:
            print("\n(no channel configured — set SLACK_WEBHOOK_URL or the SMTP_* secrets)", file=sys.stderr)
            if os.environ.get("GITHUB_ACTIONS"):  # a green run that told nobody should at least say so
                print(
                    "::warning::This message was NOT delivered: no notification channel is configured. "
                    "Set the SLACK_WEBHOOK_URL secret, or SMTP_HOST, ALERT_EMAIL_FROM and ALERT_EMAIL_TO "
                    "(docs/setup-checklist.md)."
                )
        return 0
    failed = 0
    for name, on, send in (
        ("slack", slack, lambda: send_slack(str(slack), subject, lines)),
        ("email", email, lambda: send_email(subject, lines)),
    ):
        if not on:
            continue
        try:
            send()
            print(f"sent via {name}", file=sys.stderr)
        except Exception as e:  # one channel failing must not silence the other
            failed += 1
            print(f"{name} delivery failed: {type(e).__name__}", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("detected")
    d.add_argument("pending", nargs="+", help="runs/pending/<RUN_TS>.json file(s)")
    sub.add_parser("issue")
    sub.add_parser("digest")
    sub.add_parser("failure")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    if args.cmd == "detected":
        merged: dict[str, Any] = {"watches": [], "notice_log_errors": []}
        for f in args.pending:
            data = json.loads(Path(f).read_text(encoding="utf-8"))
            stem = Path(f).stem
            merged["watches"].extend(
                {**w, "detected_run_ts": stem} if RUN_TS_RE.match(stem) else w
                for w in data.get("watches") or []
                if isinstance(w, dict)
            )
            merged["notice_log_errors"].extend(
                e for e in data.get("notice_log_errors") or [] if e not in merged["notice_log_errors"]
            )
        subject, lines = build_detected(root, merged)
    elif args.cmd == "issue":
        subject, lines = build_issue()
    elif args.cmd == "failure":
        run = (
            f"{repo_url()}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
            if repo_url()
            else "(see the Actions tab)"
        )
        if os.environ.get("CHECK_RESULT") == "success":
            # The documents were read; what failed came after (commit, heads-up, wake-up).
            subject = "Terms Drift Monitor: today's check ran, but publishing or notifying FAILED"
            lines = [
                "Every document was checked, but a later step failed: the results may not be committed, "
                "a heads-up may not have been delivered, or the review may not have started.",
                f"Run log: {run}",
            ]
        else:
            subject = "Terms Drift Monitor: today's check FAILED — documents were not all checked"
            lines = [
                "The daily check did not complete, so changes posted today may not have been seen.",
                f"Run log: {run}",
            ]
    else:
        subject, lines = build_digest(root)
    return deliver(subject, lines, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
