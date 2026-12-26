#!/usr/bin/env python3
"""File the GitHub issue for each alert the reviewing agent recorded, from GitHub Actions.

The reviewing agent classifies a change, commits `alerts/<id>/<run>/analysis.md` and records
the alert in `register/watch-state.json` (`check.py record-alert`). It does not file the
issue: a Managed Agents session's repository token is applied to git clone and push, and a
call to the issues API from the sandbox is refused. So the issue is filed here, by
`.github/workflows/file-alerts.yml`, with the workflow's own token:

    file_alerts.py file --out filed.json     one issue per open alert that has none
    file_alerts.py apply --from filed.json   write each issue's URL into the state file

`file` changes nothing in the working tree, so the workflow can retry `apply` on a newer
commit when its push loses a race. A second run never files twice: each issue carries a
marker naming its alert, and an issue this workflow already opened for an alert is reused.
A reused issue is announced again: the run that opened it did not get as far as linking it,
so its notice may never have gone out, and a second notice costs less than a missed one.

The state file is in the agent's write lane, so nothing in it is trusted as written: the
title is built from the register (human-owned) plus a severity and a deadline that are
checked here, an alert whose id does not name a watch in the register is skipped, and one
run opens at most MAX_NEW_PER_RUN issues (the rest wait for the next run, and the run fails).
The body is the agent's analysis, which quotes counterparty text; only titles and links
leave GitHub (the workflow's notice).

Environment: GITHUB_TOKEN, GITHUB_REPOSITORY (else the origin remote), DEFAULT_BRANCH,
GITHUB_SERVER_URL, GITHUB_API_URL, GITHUB_OUTPUT (subject/body of the notice to send).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
from registerlib import load_register
from validate_register import ID_RE

FILER = "github-actions[bot]"  # the workflow token's identity: an issue is reused only if it opened it
HEALTH_LABEL = "watch-health"
DISCLAIMER = "_Draft for attorney review — not legal advice. Detection by the monitor is not contractual notice._"
BODY_MAX_CHARS = 60000  # GitHub refuses an issue body over 65,536 characters
TITLE_MAX_CHARS = 240
MAX_NEW_PER_RUN = 20  # a state file listing hundreds of alerts is a fault or an attack, not a busy day
LABEL_COLORS = {check.ALERT_LABEL: "b60205", HEALTH_LABEL: "fbca04"}


class ApiError(Exception):
    pass


def api(method: str, path: str, body: Any = None) -> Any:
    """One GitHub REST call with the workflow token. Raises ApiError with the status and message."""
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": check.USER_AGENT,
        "Content-Type": "application/json",
    }
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        base + path, method=method, headers=headers, data=None if body is None else json.dumps(body).encode("utf-8")
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read() or b"{}").get("message", "")
        except ValueError:
            message = ""
        raise ApiError(check.clean_error(f"{method} {path.split('?')[0]}: HTTP {e.code} {message}")) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ApiError(check.clean_error(f"{method} {path.split('?')[0]}: {e}")) from None


def one_line(value: object) -> str:
    return " ".join(str(value or "").split())


def marker(alert_id: str) -> str:
    return f"<!-- terms-drift-alert: {alert_id} -->"


def candidates(state: dict[str, Any], reg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Open alerts with no issue yet, each checked against the register. Returns (alerts, skipped reasons)."""
    watches = {w.get("id"): w for w in reg.get("watches") or [] if isinstance(w, dict)}
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for wid, entry in sorted(state.items()):
        if not isinstance(entry, dict):
            continue
        for alert in entry.get("open_alerts") or []:
            if not isinstance(alert, dict) or alert.get("issue_url"):
                continue
            alert_id = str(alert.get("id") or "")
            head, _, run_ts = alert_id.partition("/")
            if head != wid or not ID_RE.match(wid) or not check.RUN_TS_RE.match(run_ts):
                skipped.append(f"{wid}: an open alert has no usable id")
                continue
            watch = watches.get(wid)
            if not isinstance(watch, dict):
                skipped.append(f"{alert_id}: no such watch in the register")
                continue
            shown = check.alert_display(alert, None)
            if shown["severity"] is None:
                skipped.append(f"{alert_id}: severity is not one this monitor writes")
                continue
            if alert_id in seen:  # one issue per alert; `apply` links every entry that carries the id
                continue
            seen.add(alert_id)
            out.append(
                {
                    "id": alert_id,
                    "watch": wid,
                    "run_ts": run_ts,
                    "health": not alert.get("to_hash"),
                    "severity": shown["severity"],
                    "deadline": shown["conservative_deadline"],
                    "counterparty": one_line(watch.get("counterparty")) or wid,
                    "title": one_line((watch.get("document") or {}).get("title")) or wid,
                }
            )
    return out, skipped


def issue_title(c: dict[str, Any]) -> str:
    """Register fields, a checked severity and a checked date: never page text, never the agent's words."""
    if c["health"]:
        text = f"[watch-health] {c['counterparty']} — {c['title']} cannot be read: not being monitored"
    else:
        text = f"[{c['severity']}] {c['counterparty']} — {c['title']} changed"
        if c["deadline"]:
            text += f" — act by {c['deadline']}"
    return text if len(text) <= TITLE_MAX_CHARS else text[: TITLE_MAX_CHARS - 1] + "…"


def read_analysis(root: Path, c: dict[str, Any]) -> str | None:
    """The agent's analysis.md for this alert, or None. A symlink is not followed: the directory is agent-written."""
    alerts = (root / "alerts").resolve()
    path = root / "alerts" / c["watch"] / c["run_ts"] / "analysis.md"
    try:
        if path.is_symlink() or not path.is_file() or alerts not in path.resolve().parents:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# A link in the analysis to a file of this repository, written from the repository root, as the
# agent's working directory has it. In an issue such a link resolves under /issues/ and leads nowhere.
_REPO_LINK_RE = re.compile(r"\]\((?:\./|/)?((?:alerts|snapshots|runs|register)/[A-Za-z0-9._/-]+)\)")


def absolute_links(text: str, repo_url: str, branch: str) -> str:
    """Point the analysis's repository-relative links at the files on the default branch."""

    def swap(m: re.Match[str]) -> str:
        path = m.group(1)
        return m.group(0) if ".." in path.split("/") else f"]({repo_url}/blob/{branch}/{path})"

    return _REPO_LINK_RE.sub(swap, text)


def has_disclaimer(body: str) -> bool:
    """Does the body already end with the disclaimer, however the agent dressed it (italics, bold, quotes)?"""
    last = body.rstrip().rsplit("\n", 1)[-1].strip().strip("_*\"'`> ").strip()
    return last == DISCLAIMER.strip("_")


def issue_body(root: Path, c: dict[str, Any], repo_url: str, branch: str) -> str:
    base = f"{repo_url}/blob/{branch}/alerts/{c['watch']}/{c['run_ts']}"
    analysis = read_analysis(root, c)
    lines = [marker(c["id"]), ""]
    if analysis is not None:
        lines.append(f"Analysis as committed: {base}/analysis.md")
    if not c["health"]:
        lines.append(f"What changed, line by line: {base}/diff.md")
    lines += ["Close this issue when it has been dealt with: that clears the matter from the Docket.", "", "---", ""]
    if analysis is None:
        lines.append("No analysis file was committed for this alert. See the run reports under `runs/`.")
    elif len(analysis) > BODY_MAX_CHARS:
        cut = absolute_links(analysis[:BODY_MAX_CHARS], repo_url, branch).rstrip()
        lines.append(cut + "\n\n_(cut here: the committed analysis has the rest)_")
    else:
        lines.append(absolute_links(analysis, repo_url, branch).rstrip())
    body = "\n".join(lines)
    return body if has_disclaimer(body) else body + "\n\n" + DISCLAIMER


def existing_issues(slug: str) -> dict[str, str]:
    """{marker: html_url} for alert issues this workflow already opened (open or closed)."""
    found: dict[str, str] = {}
    for page in range(1, 11):
        items = api("GET", f"/repos/{slug}/issues?labels={check.ALERT_LABEL}&state=all&per_page=100&page={page}")
        if not isinstance(items, list):
            break
        for it in items:
            if not isinstance(it, dict) or "pull_request" in it or (it.get("user") or {}).get("login") != FILER:
                continue
            first = str(it.get("body") or "").split("\n", 1)[0].strip()
            if first.startswith("<!-- terms-drift-alert: ") and it.get("html_url"):
                found.setdefault(first, str(it["html_url"]))
        if len(items) < 100:
            break
    return found


def ensure_labels(slug: str, names: set[str]) -> None:
    """Create the labels if missing: the daily prune and the Docket find alert issues by label."""
    for name in sorted(names):
        try:
            api("POST", f"/repos/{slug}/labels", {"name": name, "color": LABEL_COLORS.get(name, "ededed")})
        except ApiError as e:
            if "HTTP 422" not in str(e):  # 422: it already exists
                print(f"label {name}: {e}", file=sys.stderr)


def write_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    delimiter = f"EOF_{secrets.token_hex(16)}"
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def cmd_file(root: Path, out_path: Path) -> int:
    slug = os.environ.get("GITHUB_REPOSITORY") or check.repo_slug(root)
    if not slug:
        raise SystemExit("cannot tell which repository this is: set GITHUB_REPOSITORY")
    repo_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com').rstrip('/')}/{slug}"
    branch = os.environ.get("DEFAULT_BRANCH") or "main"
    todo, skipped = candidates(
        check.load_state(root / "register" / "watch-state.json"),
        load_register(root / "register" / "watch-register.yaml"),
    )
    result: dict[str, Any] = {"filed": [], "failed": [], "skipped": skipped}
    known: dict[str, str] = {}
    if todo:
        try:
            known = existing_issues(slug)
        except ApiError as e:
            result["failed"] = [{"id": c["id"], "error": str(e)} for c in todo]
            todo = []
        else:
            ensure_labels(slug, {check.ALERT_LABEL} | {HEALTH_LABEL if c["health"] else c["severity"] for c in todo})
    opened = 0
    for c in todo:
        title = issue_title(c)
        url = known.get(marker(c["id"]))
        new = url is None
        if new and opened >= MAX_NEW_PER_RUN:
            error = f"more than {MAX_NEW_PER_RUN} new alerts in one run: left for the next run"
            result["failed"].append({"id": c["id"], "error": error})
            continue
        if new:
            opened += 1
            labels = [check.ALERT_LABEL, HEALTH_LABEL if c["health"] else c["severity"]]
            try:
                made = api(
                    "POST",
                    f"/repos/{slug}/issues",
                    {"title": title, "body": issue_body(root, c, repo_url, branch), "labels": labels},
                )
                url = str(made["html_url"])
            except (ApiError, KeyError, TypeError) as e:
                result["failed"].append({"id": c["id"], "error": check.clean_error(str(e))})
                continue
        result["filed"].append({"id": c["id"], "url": url, "title": title, "new": new})
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    # Everything this run links is announced, reused issues included (see the module docstring).
    announce = result["filed"]
    if announce:
        write_output("subject", "Amendment alert" if len(announce) == 1 else f"{len(announce)} amendment alerts")
        write_output(
            "body",
            "\n".join(
                line
                for f in announce
                for line in (f["title"], f"Analysis, exposure, deadlines and next steps: {f['url']}")
            ),
        )
    for f in result["filed"]:
        print(f"{'filed' if f['new'] else 'already filed'}: {f['id']} -> {f['url']}")
    for s in skipped:
        print(f"skipped: {s}")
    for f in result["failed"]:
        print(f"::error::could not file the issue for {f['id']}: {f['error']}")
    if not (result["filed"] or result["failed"] or skipped):
        print("no open alert is waiting for an issue")
    return 1 if result["failed"] else 0


def cmd_apply(root: Path, from_path: Path) -> int:
    slug = (os.environ.get("GITHUB_REPOSITORY") or check.repo_slug(root) or "").lower()
    filed = {str(f["id"]): str(f["url"]) for f in json.loads(from_path.read_text(encoding="utf-8")).get("filed") or []}
    state_path = root / "register" / "watch-state.json"
    state = check.load_state(state_path)
    changed = 0
    for entry in state.values():
        if not isinstance(entry, dict):
            continue
        for alert in entry.get("open_alerts") or []:
            if not isinstance(alert, dict) or alert.get("issue_url"):
                continue
            url = filed.get(str(alert.get("id") or ""))
            ref = check.issue_ref(url) if url else None
            if ref is not None and ref[0] == slug:
                alert["issue_url"] = url
                changed += 1
    if changed:
        check.save_state(state_path, state)
    print(f"{changed} alert(s) linked to their issue")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(check.ROOT), help="repository root to read and write (default: this one)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("file").add_argument("--out", required=True)
    sub.add_parser("apply").add_argument("--from", dest="src", required=True)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    return cmd_file(root, Path(args.out)) if args.cmd == "file" else cmd_apply(root, Path(args.src))


if __name__ == "__main__":
    sys.exit(main())
