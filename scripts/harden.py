#!/usr/bin/env python3
"""GitHub-side hardening for one deployed Terms Drift Monitor repository.

The reviewing agent pushes with a token. If that token is a person's own, the
agent is indistinguishable from that person and can rewrite the scripts that
later run with the repository's secrets. This module makes the safe setup the
standard one, and checks it:

    python scripts/setup.py --verify    read-only: is this repository hardened?
    python scripts/setup.py --harden    apply what can be applied, then verify

What `--harden` applies (needs GITHUB_ADMIN_TOKEN, a token of a repository
admin, and GITHUB_PAT, the agent's token):

  * the repository variable MONITOR_ACTORS = the login that owns GITHUB_PAT, so
    the tripwire and the publish hold key on the server-verified pusher;
  * the push ruleset in agent/ruleset.json (restrict file paths outside the
    monitor's lane), where the plan offers rulesets. Where it does not, GitHub
    refuses and the code-only controls remain: the tripwire, the publish hold
    and send-notice.yml. That is reported, not treated as an error.

What it cannot do, because GitHub has no API for it: create the machine account
or issue its token. See docs/setup-checklist.md.

In agent/ruleset.json the bypass list is the repository Admin role (5), the
Maintain role (2) and the GitHub Actions app (15368, which commits snapshots/).
People who merge intake pull requests therefore need Maintain or Admin; the
machine account must have Write only.

Standard library only, so it can be imported without the Anthropic SDK.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API = "https://api.github.com"
ROOT = Path(__file__).resolve().parent.parent
RULESET_PATH = ROOT / "agent" / "ruleset.json"
VARIABLE = "MONITOR_ACTORS"
OK, WARN, FAIL = "ok", "warn", "FAIL"

Call = Callable[[str, str, str, Any], tuple[int, Any]]


@dataclass(frozen=True)
class Finding:
    level: str
    msg: str

    def __str__(self) -> str:
        return f"[{self.level:>4}] {self.msg}"


def call(token: str, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    """One GitHub REST call: (status, parsed JSON or {}). HTTP errors are returned, not raised."""
    req = urllib.request.Request(
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "TermsDriftMonitor-setup",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw) if raw else {}
        except ValueError:
            return e.code, {"message": raw.decode("utf-8", "replace")[:200]}


def slug_from_url(url: str) -> str | None:
    m = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def load_ruleset(path: Path = RULESET_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def restricted_paths(ruleset: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for rule in ruleset.get("rules") or []:
        if isinstance(rule, dict) and rule.get("type") == "file_path_restriction":
            out.update((rule.get("parameters") or {}).get("restricted_file_paths") or [])
    return out


def actors(value: object) -> list[str]:
    return [a.strip().lower() for a in str(value or "").split(",") if a.strip()]


def _message(data: Any) -> str:
    return str(data.get("message") if isinstance(data, dict) else data)[:200]


def token_owner(pat: str, api: Call = call) -> str | None:
    status, user = api(pat, "GET", "/user", None)
    return str(user["login"]) if status == 200 and isinstance(user, dict) and user.get("login") else None


# What the agent's token must NOT carry, and why. A fine-grained token cannot be asked what
# it holds, so each is probed with a read that only that permission allows.
SCOPE_PROBES = (
    (
        "Actions",
        "actions/runs?per_page=1",
        'with Actions write it can start daily-check with "reviewed" ticked and release its own hold',
    ),
    (
        "Issues",
        "issues?per_page=1",
        "with Issues write it can close or bury the SECURITY issue the hold looks for",
    ),
)


def token_scope(slug: str, pat: str, private: object, api: Call = call) -> list[Finding]:
    """Does the agent's token carry more than Contents? Probed, because GitHub does not list a token's permissions."""
    if private is not True:
        return [
            Finding(
                WARN,
                "the agent's token could not be checked for extra permissions: this repository is not private, so "
                "GitHub answers these reads for any token. Confirm in the token's settings that it carries "
                "Contents: Read and write and nothing else",
            )
        ]
    out: list[Finding] = []
    unknown: list[str] = []
    for name, path, why in SCOPE_PROBES:
        status, _ = api(pat, "GET", f"/repos/{slug}/{path}", None)
        if status == 200:
            out.append(
                Finding(
                    FAIL,
                    f"the agent's token carries the {name} permission: {why}. Reissue it with Contents: Read and "
                    "write and nothing else (docs/setup-checklist.md, step 2)",
                )
            )
        elif status not in (403, 404):
            unknown.append(f"{name} ({status})")
    if unknown:
        out.append(Finding(WARN, f"the agent's token could not be checked for: {', '.join(unknown)}. Run again"))
    if not out:
        # Workflows is write-only and has no read to probe: that one stays a matter of the token's settings.
        out.append(Finding(OK, "the agent's token carries neither Actions nor Issues permission"))
    return out


def verify(slug: str, pat: str, admin: str | None = None, api: Call = call) -> list[Finding]:
    """Is the agent's token a separate, write-only account, and is the repository set up to hold it to its lane?"""
    out: list[Finding] = []
    login = token_owner(pat, api)
    if login is None:
        return [Finding(FAIL, "GITHUB_PAT was refused by GitHub (GET /user): check the token")]
    status, repo = api(pat, "GET", f"/repos/{slug}", None)
    perms = repo.get("permissions") if status == 200 and isinstance(repo, dict) else None
    if not isinstance(perms, dict):
        return [Finding(FAIL, f"GITHUB_PAT cannot read {slug}: {_message(repo)}")]
    if not perms.get("push"):
        out.append(Finding(FAIL, f"the agent's token ({login}) cannot push to {slug}: it needs Write"))
    elif perms.get("admin") or perms.get("maintain"):
        out.append(
            Finding(
                FAIL,
                f"the agent's token belongs to {login}, who administers this repository. The agent would push as "
                "that person, bypass any ruleset and be invisible to the tripwire. Issue the token from a separate "
                "machine account that has Write access only (docs/setup-checklist.md, step 2)",
            )
        )
    else:
        out.append(Finding(OK, f"the agent's token belongs to {login}, whose role here is Write only"))
    out += token_scope(slug, pat, repo.get("private"), api)

    reader = admin or pat
    status, var = api(reader, "GET", f"/repos/{slug}/actions/variables/{VARIABLE}", None)
    if status == 200 and isinstance(var, dict):
        if login.lower() in actors(var.get("value")):
            out.append(Finding(OK, f"{VARIABLE} names {login}: the tripwire keys on the verified pusher"))
        else:
            out.append(Finding(FAIL, f"{VARIABLE} does not name {login} — run: python scripts/setup.py --harden"))
    elif status == 404:
        out.append(Finding(FAIL, f"{VARIABLE} is not set — run: python scripts/setup.py --harden"))
    else:
        # Not a warning: unset, the tripwire cannot tell the agent from a person and the intake
        # job will run for the agent's account. The agent's own token cannot read variables, so
        # "could not be read" is the normal answer until an admin token is supplied.
        out.append(
            Finding(
                FAIL,
                f"{VARIABLE} could not be confirmed ({status}): the agent's token cannot read repository "
                "variables. Set GITHUB_ADMIN_TOKEN (an admin's token, used for this check only) and run again",
            )
        )

    want = restricted_paths(load_ruleset())
    status, rulesets = api(reader, "GET", f"/repos/{slug}/rulesets?includes_parents=true&per_page=100", None)
    if status != 200 or not isinstance(rulesets, list):
        out.append(
            Finding(
                WARN,
                f"no push ruleset: GitHub answered {status} ({_message(rulesets)}). The code-only controls apply "
                "(tripwire, publish hold); the ruleset needs a plan that offers push rulesets",
            )
        )
        return out
    have: set[str] = set()
    for rs in rulesets:
        if not isinstance(rs, dict) or rs.get("enforcement") != "active" or rs.get("target") != "push":
            continue
        owner_path = "orgs" if rs.get("source_type") == "Organization" else "repos"
        status, detail = api(reader, "GET", f"/{owner_path}/{rs.get('source') or slug}/rulesets/{rs.get('id')}", None)
        if status == 200 and isinstance(detail, dict):
            have |= restricted_paths(detail)
    if want <= have:
        out.append(Finding(OK, "an active push ruleset restricts every path outside the monitor's lane"))
    elif have:
        missing = ", ".join(sorted(want - have)[:6])
        out.append(Finding(WARN, f"the push ruleset does not cover: {missing} — run: python scripts/setup.py --harden"))
    else:
        out.append(Finding(WARN, "no active push ruleset restricts file paths — run: python scripts/setup.py --harden"))
    return out


def harden(slug: str, pat: str, admin: str, api: Call = call) -> list[str]:
    """Set MONITOR_ACTORS and apply agent/ruleset.json. Returns what happened, line by line."""
    log: list[str] = []
    login = token_owner(pat, api)
    if login is None:
        return ["GITHUB_PAT was refused by GitHub: nothing changed"]

    status, var = api(admin, "GET", f"/repos/{slug}/actions/variables/{VARIABLE}", None)
    current = actors(var.get("value")) if status == 200 and isinstance(var, dict) else []
    value = ",".join(dict.fromkeys([*current, login.lower()]))
    if status == 200:
        status, data = api(admin, "PATCH", f"/repos/{slug}/actions/variables/{VARIABLE}", {"value": value})
    else:
        status, data = api(admin, "POST", f"/repos/{slug}/actions/variables", {"name": VARIABLE, "value": value})
    log.append(
        f"{VARIABLE} = {value}"
        if status in (201, 204)
        else f"{VARIABLE} could not be set ({status}: {_message(data)}) — the admin token needs Variables: write"
    )

    spec = load_ruleset()
    status, existing = api(admin, "GET", f"/repos/{slug}/rulesets?includes_parents=false&per_page=100", None)
    if status != 200 or not isinstance(existing, list):
        log.append(
            f"ruleset not applied: GitHub answered {status} ({_message(existing)}). "
            "Push rulesets are not offered for this repository on its plan; the code-only controls apply"
        )
        return log
    found = next((r for r in existing if isinstance(r, dict) and r.get("name") == spec["name"]), None)
    if found:
        status, data = api(admin, "PUT", f"/repos/{slug}/rulesets/{found['id']}", spec)
    else:
        status, data = api(admin, "POST", f"/repos/{slug}/rulesets", spec)
    log.append(
        f"ruleset {spec['name']!r} {'updated' if found else 'created'}"
        if status in (200, 201)
        else f"ruleset not applied ({status}: {_message(data)}) — the code-only controls apply"
    )
    return log
