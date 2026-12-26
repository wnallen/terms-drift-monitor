#!/usr/bin/env python3
"""Provision (or re-sync) the Terms Drift Monitor managed agent.

Control plane, applied declaratively from the YAML in agent/:
  1. Environment  (agent/environment.yaml)
  2. Agent        (agent/terms-drift-monitor.agent.yaml) — updates create a new version
  3. Scheduled deployment (agent/deployment.yaml)       — weekly backstop cron, budget, repo mount

Before provisioning it checks the GitHub side (scripts/harden.py): the agent's token
must belong to a separate machine account with Write access only, named in the
repository variable MONITOR_ACTORS. It refuses to provision otherwise.

    python scripts/setup.py --verify             read-only report
    python scripts/setup.py --harden             set MONITOR_ACTORS + the push ruleset, then report
                                                 (needs GITHUB_ADMIN_TOKEN as well)
    python scripts/setup.py --allow-unhardened   provision anyway (you accept the risk)
    python scripts/setup.py --drift              has agent/ changed since the last run? (no token needed)

Run once, and again only when the YAML under agent/ changes. Adding or changing
watches does NOT need a re-run: the daily workflow does the fetching.

Resource IDs are stored in config/anthropic.json; re-running this script updates
the existing resources in place instead of creating duplicates. Commit that file.

Required environment:
  ANTHROPIC_API_KEY   (or an `ant auth login` profile)
  GITHUB_PAT          fine-grained PAT for this repository:
                      Contents: Read and write, and nothing else
                      issued from a machine account, not your own (no Issues, no Workflows,
                      no Pull requests, no Administration). The account must be a
                      member of the organization that owns the repository, the
                      token must name that organization as resource owner, and an
                      organization owner must approve it
Optional:
  GITHUB_ADMIN_TOKEN           a repository admin's token, for --harden and a fuller --verify
                               (fine-grained, same resource owner: Administration
                               read/write, Variables read/write)
  TERMS_DRIFT_MONITOR_REPO_URL   override the repo URL (default: origin remote)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import harden
from registerlib import DIGEST_KEY, ROOT, agent_config_digest, warn_agent_drift

if TYPE_CHECKING:
    import anthropic

CONFIG_PATH = ROOT / "config" / "anthropic.json"


def load_yaml(rel: str) -> dict:
    with open(ROOT / rel) as f:
        return yaml.safe_load(f)


def load_ids() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    return {}


def save_ids(ids: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(ids, indent=2) + "\n")


def repo_url() -> str:
    url = os.environ.get("TERMS_DRIFT_MONITOR_REPO_URL")
    if url:
        return url
    url = subprocess.check_output(["git", "-C", str(ROOT), "remote", "get-url", "origin"], text=True).strip()
    # Normalize ssh remotes to https for the github_repository resource.
    if url.startswith("git@github.com:"):
        url = "https://github.com/" + url.removeprefix("git@github.com:")
    return url.removesuffix(".git")


def sync_environment(client: anthropic.Anthropic, ids: dict) -> str:
    spec = load_yaml("agent/environment.yaml")
    # The allowlist is exactly what agent/environment.yaml says (GitHub only): the reviewing
    # agent fetches nothing, so no counterparty host is ever added here.
    if ids.get("environment_id"):
        env = client.beta.environments.update(ids["environment_id"], config=spec["config"])
        print(f"environment updated: {env.id}")
        return env.id
    try:
        env = client.beta.environments.create(name=spec["name"], config=spec["config"])
    except Exception as e:
        if getattr(e, "status_code", None) != 409:
            raise
        # Name already exists (config/anthropic.json was lost) — adopt it.
        env = next(e for e in client.beta.environments.list() if e.name == spec["name"])
        client.beta.environments.update(env.id, config=spec["config"])
        print(f"environment adopted by name: {env.id}")
        return env.id
    print(f"environment created: {env.id}")
    return env.id


def sync_agent(client: anthropic.Anthropic, ids: dict) -> tuple[str, int]:
    spec = load_yaml("agent/terms-drift-monitor.agent.yaml")
    fields = {k: spec[k] for k in ("name", "description", "model", "system", "tools")}
    if ids.get("agent_id"):
        # Declarative apply: omit `version` so the update applies unconditionally.
        agent = client.beta.agents.update(ids["agent_id"], **fields)
        print(f"agent updated: {agent.id} (version {agent.version})")
    else:
        agent = client.beta.agents.create(**fields)
        print(f"agent created: {agent.id} (version {agent.version})")
    return agent.id, agent.version


def deployment_params(agent_id: str, environment_id: str, pat: str) -> dict:
    spec = load_yaml("agent/deployment.yaml")
    outcome = spec["outcome"]
    return {
        "name": spec["name"],
        "agent": agent_id,  # string form: each firing uses the agent's latest version
        "environment_id": environment_id,
        "schedule": spec["schedule"],
        "budget": {
            "type": "limit",
            "max_list_cost": {"amount": spec["budget_cents"], "currency": "USD"},
        },
        "resources": [
            {
                "type": "github_repository",
                "url": repo_url(),
                "authorization_token": pat,
                # Default branch checkout — the register/skill state as of each run.
            }
        ],
        "initial_events": [
            {
                "type": "user.define_outcome",
                "description": outcome["description"],
                "rubric": {"type": "text", "content": outcome["rubric"]},
                "max_iterations": outcome["max_iterations"],
            }
        ],
    }


def sync_deployment(client: anthropic.Anthropic, ids: dict, params: dict) -> str:
    if ids.get("deployment_id"):
        dep = client.beta.deployments.update(ids["deployment_id"], **params)
        print(f"deployment updated: {dep.id}")
    else:
        dep = client.beta.deployments.create(**params)
        print(f"deployment created: {dep.id}")
    upcoming = getattr(dep.schedule, "upcoming_runs_at", None)
    if upcoming:
        print("next scheduled runs (UTC):", ", ".join(str(t) for t in upcoming[:3]))
    return dep.id


def github_checks(args: argparse.Namespace, pat: str) -> None:
    """Report (and with --harden, first apply) the GitHub-side hardening; exit if it must stop here."""
    slug = harden.slug_from_url(repo_url())
    if slug is None:
        sys.exit("the repository URL is not a github.com URL — cannot check the GitHub side.")
    admin = os.environ.get("GITHUB_ADMIN_TOKEN") or None
    if args.harden:
        if not admin:
            sys.exit("--harden needs GITHUB_ADMIN_TOKEN: a token of a repository admin (never the agent's token).")
        for line in harden.harden(slug, pat, admin):
            print(line)
    findings = harden.verify(slug, pat, admin)
    for f in findings:
        print(f)
    failed = [f for f in findings if f.level == harden.FAIL]
    if args.harden or args.verify:
        sys.exit(1 if failed else 0)
    if failed and not args.allow_unhardened:
        sys.exit(
            "\nNot provisioning: the agent's token is not held to its lane (see above, and docs/setup-checklist.md "
            "step 2). Fix it, or re-run with --allow-unhardened to accept the risk."
        )
    if failed:
        print("\nWARNING: provisioning although the checks above failed (--allow-unhardened).")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--verify", action="store_true", help="report the GitHub-side hardening and exit")
    ap.add_argument("--harden", action="store_true", help="apply MONITOR_ACTORS and the push ruleset, then report")
    ap.add_argument("--allow-unhardened", action="store_true", help="provision even if the checks fail")
    ap.add_argument(
        "--drift",
        action="store_true",
        help="say whether agent/ has changed since the last provisioning, and exit (needs no token)",
    )
    args = ap.parse_args()

    if args.drift:
        if not warn_agent_drift():
            print("deployed agent matches agent/" if CONFIG_PATH.exists() else "no agent provisioned yet")
        return

    pat = os.environ.get("GITHUB_PAT")
    if not pat:
        sys.exit(
            "GITHUB_PAT is required (fine-grained PAT for this repo: "
            "Contents read/write only). It is stored server-side "
            "on the deployment and never echoed back."
        )

    github_checks(args, pat)

    import anthropic

    lint = subprocess.run([sys.executable, str(ROOT / "scripts" / "validate_register.py")], check=False)
    if lint.returncode != 0:
        sys.exit("register has errors — fix them (see above) before provisioning.")

    client = anthropic.Anthropic()
    ids = load_ids()

    ids["environment_id"] = sync_environment(client, ids)
    ids["agent_id"], ids["agent_version"] = sync_agent(client, ids)
    ids["deployment_id"] = sync_deployment(client, ids, deployment_params(ids["agent_id"], ids["environment_id"], pat))
    ids[DIGEST_KEY] = agent_config_digest()  # what was just published: `--drift` and run_now.py compare against it
    save_ids(ids)

    print(f"\nIDs written to {CONFIG_PATH.relative_to(ROOT)} — commit this file.")
    print("Test a run now without waiting for the schedule:  python scripts/run_now.py")


if __name__ == "__main__":
    main()
