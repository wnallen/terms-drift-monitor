"""Shared, dependency-light helpers for reading register/watch-register.yaml.

Used by setup.py (host allowlist derivation) and validate_register.py (lint),
and importable from tests without the Anthropic SDK installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

ROOT = Path(__file__).resolve().parent.parent
REGISTER_PATH = ROOT / "register" / "watch-register.yaml"

# Statuses whose hosts must stay reachable: active is checked every run, paused
# is kept warm so un-pausing never needs a setup re-sync.
ALLOWLISTED_STATUSES = ("active", "paused")
# Managed Agents caps environment allowed_hosts / web_fetch allowed_domains.
MAX_ALLOWLIST_HOSTS = 64


def load_register(path: Path = REGISTER_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        reg = yaml.safe_load(f)
    return reg if isinstance(reg, dict) else {}


def allowlist_host(url: str | None) -> str | None:
    """Bare lowercase hostname suitable for an allowlist, or None if not allowlistable."""
    if not url:
        return None
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    if not host or "." not in host or host.replace(".", "").isdigit():
        return None  # empty, single-label, or IPv4 — not allowlistable
    if ":" in host:
        return None  # IPv6 literal
    return host


def register_hosts(reg: dict[str, Any]) -> list[str]:
    """Hostnames of every active/paused watch — the only sites the monitor may reach.

    Returned sorted, as bare lowercase hostnames (the format both the
    environment allowed_hosts and the web_fetch allowed_domains expect). The
    two lists differ on subdomains: allowed_hosts matches the exact hostname,
    while a web_fetch allowed_domains entry also covers its subdomains. Every
    registered hostname is therefore listed verbatim (so allowed_hosts always
    covers it), and for `www.` hosts the bare parent is added alongside so the
    tool-side list covers both spellings. Raises ValueError when the
    platform's allowlist cap is exceeded.
    """
    hosts: set[str] = set()
    for w in reg.get("watches") or []:
        if not isinstance(w, dict) or w.get("status") not in ALLOWLISTED_STATUSES:
            continue
        doc = w.get("document") or {}
        if not isinstance(doc, dict) or doc.get("fetch") == "drill":
            continue  # a drill watch is generated locally: its URL is a label and must not open the network
        for url in (doc.get("url"), doc.get("change_log_url")):
            host = allowlist_host(url)
            if host is None:
                continue
            hosts.add(host)
            if host.startswith("www."):
                hosts.add(host[4:])
    out = sorted(hosts)
    if len(out) > MAX_ALLOWLIST_HOSTS:
        raise ValueError(
            f"{len(out)} watch hosts exceed the {MAX_ALLOWLIST_HOSTS}-domain allowlist limit — split the register."
        )
    return out


# --- the deployed agent -------------------------------------------------------

AGENT_FILES = ("agent/terms-drift-monitor.agent.yaml", "agent/environment.yaml", "agent/deployment.yaml")
DIGEST_KEY = "agent_config_sha256"


def agent_config_digest(root: Path = ROOT) -> str:
    """One hash over what scripts/setup.py publishes: the parsed YAML, so a comment edit does not count."""
    h = hashlib.sha256()
    for rel in AGENT_FILES:
        spec = yaml.safe_load((root / rel).read_text(encoding="utf-8"))
        h.update(rel.encode() + b"\0" + json.dumps(spec, sort_keys=True, default=str).encode() + b"\0")
    return h.hexdigest()


def agent_drift(root: Path = ROOT) -> str | None:
    """Why the deployed agent may not match agent/, or None when it does (or nothing is deployed yet).

    setup.py records the digest of the files it published in config/anthropic.json. The
    system prompt, the grading rubric, the budget and the network rules reach the platform
    only when setup.py runs: a repository whose agent/ files moved on since (a merge from
    the template, say) keeps running the old ones, and nothing else says so.
    """
    config = root / "config" / "anthropic.json"
    if not config.exists():
        return None
    try:
        recorded = json.loads(config.read_text(encoding="utf-8")).get(DIGEST_KEY)
        current = agent_config_digest(root)
    except (OSError, ValueError, yaml.YAMLError, AttributeError) as e:
        return f"could not compare the deployed agent with agent/ ({type(e).__name__})"
    if not recorded:
        return (
            "config/anthropic.json does not record which agent/ files were deployed, so the deployed agent "
            "cannot be checked against them. Run scripts/setup.py once and commit config/anthropic.json."
        )
    if recorded != current:
        return (
            "The files under agent/ have changed since scripts/setup.py last ran: the deployed agent still has "
            "the earlier system prompt, rubric, budget or network rules. Run scripts/setup.py and commit "
            "config/anthropic.json."
        )
    return None


def warn_agent_drift(root: Path = ROOT) -> str | None:
    """Print the drift, as a workflow warning when in GitHub Actions. Returns what was printed."""
    drift = agent_drift(root)
    if drift:
        print(f"::warning::{drift}" if os.environ.get("GITHUB_ACTIONS") else f"warning: {drift}", file=sys.stderr)
    return drift
