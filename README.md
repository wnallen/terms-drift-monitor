<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/banner-dark.png">
  <img alt="Terms Drift Monitor — catch unilateral amendments to incorporated terms before the objection window closes" src="docs/img/banner-light.png">
</picture>

# Terms Drift Monitor

Watches the terms documents your executed agreements incorporate by reference — DPAs,
AUPs, subprocessor lists, SLAs, security addenda, AI/model terms — and catches
unilateral amendments before the notice or objection window expires silently.

Every day a small script fetches each watched page, snapshots it and compares it with
yesterday's. No AI is involved in that step, so there is nothing to hallucinate a
change and a quiet day costs nothing. Only when a page actually changed is a Claude
agent woken to read the diff, classify it, map which executed agreements are exposed
and write up next steps. You hear about it in Slack or email, with the deadline.

![The Docket: open matters in deadline order (example data)](docs/img/docket.png)

## Start here

| You are… | Read |
|---|---|
| **A lawyer who will use it** | [`docs/lawyer-guide.md`](docs/lawyer-guide.md) — one page, no code: what to watch, what to do when an alert arrives, how to read the deadlines. |
| **Setting it up for a lawyer** | [`docs/setup-checklist.md`](docs/setup-checklist.md) — about 30 minutes, once, ending with two links to hand over. |
| **Assessing whether it is safe to run** | [`docs/hardening.md`](docs/hardening.md) — the security model. |

The rest of this page is the reference: how it works, what is in the repository, and
how the deadlines are computed.

## Important

Every output from this tool is a draft for attorney review — not legal advice, not a legal conclusion, not a substitute for a lawyer. This tool may make review faster; it does not replace it.

This tool does not represent the creator's legal positions: it is a tool. Where a tool includes a checklist item, a suggested framework, a risk flag, or a characterization of case law or regulatory guidance, that is an aid to the reviewing attorney's own analysis, not a statement of the author's view of the law. The law in many of these areas is unsettled and evolving. The attorney using the tool — not the tool, and not the author — is responsible for the legal positions taken in their work product.

No attorney-client relationship is created by using this tool, by copying or forking this repository, or by opening an issue, pull request or security report here or otherwise corresponding with the author or contributors. Do not post confidential or privileged information in this repository.

Do not rely on this tool as your only record of a deadline. It can miss a change, misread a page, or compute a date from an assumption that does not hold for your agreement; the dates it shows are aids for checking against the executed agreement, not determinations. Keep your own calendar and verify every date before acting on it.

The vendors, agreements, people and addresses in the examples, screenshots and tests are fictitious.

## Using it (no code)

Everything day-to-day happens in three places. None needs a terminal.

| You want to… | Do this |
|---|---|
| **Watch a document** | *Issues → New issue → Watch a document*. Fill in the form from the executed agreement and submit. A pull request appears within a minute; **merge it** to start watching. |
| **Record a vendor's notice** | *Issues → New issue → Log a vendor notice*. Deadlines that "run from notice" are then counted from the date you give, not from a guess. Merge the pull request. |
| **Act on an alert** | Open the link in the Slack/email alert. The issue holds what changed, who is exposed, the deadlines and ordered next steps. **Close the issue** when dealt with. |
| **See where everything stands** | Open **the Docket** — one page with every open deadline, every version of every document with a redline between any two, and who is exposed. See below. |

What arrives in Slack / email:

1. **Heads-up** — within minutes of the daily check seeing a change: which document,
   which agreements, and the deadlines. It says *unclassified*: it may be cosmetic.
2. **Alert** — when the agent has classified the change as material or substantive:
   severity, and a link to the full analysis. Cosmetic changes produce no alert.
3. **Weekly digest** — Mondays: how many documents are watched, open alerts by
   deadline, and anything that is *not* being monitored because the page can't be
   read. If the digest stops arriving, the monitor has stopped.
4. **Failure notice** — if a daily check itself fails.

## The Docket

`scripts/dashboard.py` turns the repository into one self-contained page. It is a
view, never a source: no model writes it, it stores nothing, and it can be rebuilt
from the repository at any time.

| View | What it answers |
|---|---|
| **Docket** | What needs me, in deadline order. Each matter leads with a day count, shows both readings of the deadline (conservative and latest plausible), the rights that could apply, the agreements exposed and their owners, and says so when a window runs from notice and none is logged. One click to the redline, the analysis, the issue, a calendar entry, or an objection skeleton. Filter to one owner's matters; copy a plain-text status memo. |
| **Documents** | Everything watched, with a 12-month change strip, last change, last read and status. Open one to **read any version or redline any two** (inline or side by side, changes only or in full, `j`/`k` to step through), see the version history with the size of each change and the sections touched, the rights with a what-if date calculator, the incorporating agreements, and the notices logged. |
| **Calendar** | Open deadlines and renewals on a timeline and as an agenda, plus `deadlines.ics` — subscribe once and deadlines appear in Outlook / Google Calendar with reminders. |
| **Exposure** | Agreements → the online terms each pulls in, owner, renewal (flagged as leverage inside 90 days), and a vendor × document-type coverage grid that shows what is *not* being watched. |
| **Activity** | Every version, alert, notice and review session, newest first, with the run reports. |
| **Toolkit** | Paste a link to open the *Watch a document* form filled in (duplicates caught, type guessed); a **bookmark button** that does the same from any vendor's page; the deadline calculator; CSV / calendar / memo exports; and a list of gaps in the register that would make an alert less useful. |

Press `/` anywhere to jump to a document, an agreement or an action.

**Four ways to open it**

```bash
python scripts/dashboard.py --open          # build from this repository and open it
python scripts/dashboard.py --demo --open   # the same page over an invented, fully worked docket
```

- **From Actions, nothing to set up:** every run of the `dashboard` workflow (after
  each daily check, and whenever the register, an alert or a review changes) attaches
  the page as the `docket` artifact. Download, unzip, open `index.html`.
- **As a web page:** set the repository variable `DASHBOARD_PAGES` to `true`, choose
  *GitHub Actions* as the source under *Settings → Pages*, and run the `dashboard`
  workflow. Then set the variable `DASHBOARD_URL` to the page's address and the
  heads-up and weekly digest will link to it; the calendar feed is `deadlines.ics`
  beside it.

- **As a file that keeps itself current, in a drive you already control:** set the
  repository variable `DOCKET_DRIVE` to `sharepoint`, `gdrive` or both, and every
  build overwrites one `Docket.html` (and `deadlines.ics`) in a SharePoint / OneDrive
  library or a Google shared drive (`scripts/deliver.py`). The drive's desktop sync
  client keeps a copy on each lawyer's machine: they bookmark that file once and
  never download again. Who can read it is whoever the drive already lets into that
  folder. No credential is stored: GitHub issues the job a short-lived identity
  token that the drive accepts only for this repository's default branch. Setup:
  [`docs/setup-checklist.md`](docs/setup-checklist.md), step 5, Option B.

> **Before publishing to Pages:** on most GitHub plans a Pages site is public even
> when the repository is private. The page contains the register — agreement names,
> owners, renewal dates, your notes — and the text of the watched documents. Publish
> only if that is acceptable, or use private Pages (Enterprise Cloud), or deliver it
> to a drive, or stay with the artifact and the local build.

The page loads nothing from the network and its Content-Security-Policy forbids it
to. Counterparty text is embedded as inert data and only ever rendered as text
(`docs/hardening.md`). Day counts are worked out when the page is opened, in the
register's timezone, so a page built yesterday still counts correctly today.

## How it works

```
 daily, no AI (.github/workflows/daily-check.yml)
 ┌───────────────────────────────┐      ┌──────────────────────────────────────┐
 │ check  (no token, no secrets) │      │ publish  (holds the token)           │
 │  curl or headless browser     │ ───▶ │  scripts/publish.py accepts ONLY     │
 │  → normalize → sha256         │ files│  snapshots/ alerts/ runs/pending/    │
 │  → snapshot → diff → clocks   │      │  + checker fields of the state file  │
 │  scripts/check.py run         │      │  → commit → heads-up → wake agent    │
 └───────────────────────────────┘      └──────────────────┬───────────────────┘
                                                            │ only if something changed
                                                            ▼
                                         Claude agent (Anthropic Managed Agents)
                                          mounts this repo, no route to the web
                                          reads runs/pending/ → classify → exposure
                                          → confirm clocks → analysis → push
                                                            │
                                                            ▼
                              file-alerts.yml → GitHub issue → Slack / email
```

Design choices worth knowing:

- **Code detects, the model interprets.** Fetching, normalizing, hashing, diffing and
  deadline arithmetic are deterministic scripts with tests. The model only reads a
  diff that code has already proved exists, and may never move a computed deadline
  later.
- **Detection is daily; review is on demand.** A change is seen within a day, which
  also pins down *when* it was posted to a one-day range — the fact a "runs from
  posting" window turns on. The agent runs only for real changes, plus a weekly
  backstop that picks up anything a failed wake-up left queued.
- **The time of day is GitHub's, not yours.** GitHub starts scheduled workflows late,
  by hours on a quiet repository. The daily check therefore has three slots, at 04:23,
  08:23 and 12:23 UTC; the first one GitHub starts does the day's check and the others
  stop at once. Expect the check, and the Monday digest, some time in the US morning,
  not at a fixed minute.
- **The session with a model in it never touches the internet.** Hostile pages are
  fetched in a job with no credentials; the agent sees only committed text. Adding a
  watch therefore needs no allowlist change and no re-provisioning.
- **Pages built by JavaScript are handled, and empty reads are failures.** Set
  `document.fetch: rendered` (the form does this for you when a test fetch comes
  back empty) to fetch with a headless browser. A fetch that yields almost no text
  is treated as "can't read the document", never as the document.
- **The repo is the system of record.** Register, snapshots, diffs, alerts and run
  reports are plain YAML/JSON/Markdown in this repository. Clone it and you hold
  everything; nothing is lost if you leave either platform.
- **The methodology is a repo skill.** `.claude/skills/terms-drift-monitor-run/SKILL.md`
  is version-controlled next to the register — change it with a PR.

## Repository layout

| Path | Owner | Contents |
|---|---|---|
| `register/watch-register.yaml` | **you** (via the form) | One entry per watched URL, with exposure mapping and notice/objection rights. See `register/README.md`. |
| `register/notice-log.yaml` | **you** (via the form) | Vendor notices received — the trigger date for windows that run from notice. |
| `register/watch-state.json` | daily check + agent | Last hashes, check times, failure counts (check); open/closed alerts (agent). |
| `snapshots/<id>/` | daily check | Append-only normalized snapshots + metadata. |
| `alerts/<id>/<run>/` | daily check + agent | `diff.md` and any `changelog.md` (check); `analysis.md` (agent). |
| `runs/pending/` | daily check | Queue of detected changes awaiting review. Empty when everything is reviewed. |
| `runs/` | agent | One report per review session. |
| `.github/ISSUE_TEMPLATE/` | you | The two forms. |
| `.github/workflows/` | you | `daily-check` (detect), `file-alerts` (file the issue for each reviewed alert and deliver it), `notify-on-alert` (deliver an alert issue a person opens), `intake` (forms → PRs), `dashboard` (build the Docket), `ci`, `protected-paths-guard` (tripwire), `hold` (the gate before any job that runs scripts with secrets), `send-notice` (the sender; runs no repository code), `test-notice` (check your Slack/email secrets). `daily-check` run by hand with **drill** ticked simulates a change end to end (`docs/drill.md`). |
| `.claude/skills/terms-drift-monitor-run/` | you (via PR) | The review methodology the agent follows. |
| `agent/` | you | Agent, environment, and deployment definitions. |
| `scripts/dashboard.py`, `scripts/dashboard/` | you | The Docket page and calendar feed (above). `scripts/demo.py` writes the invented dataset behind `--demo`. `scripts/deliver.py` puts the built page in a firm drive when `DOCKET_DRIVE` is set. |
| `scripts/` | you | `check.py` (fetch → snapshot → diff → queue; `pending`/`record-alert`/`resolve` for the agent), `normalize.py`, `render.py` (headless browser), `drill.py` (the simulated page behind a drill), `clocks.py` (deadline arithmetic), `difftool.py` (time-bounded diff), `publish.py` (the gate between the two jobs), `notify.py` (Slack/email), `intake.py` (forms), `setup.py`, `run_now.py`, `validate_register.py`, `registerlib.py`. |
| `tests/` | you | Regression tests for all of the above — run by CI. |
| `docs/` | you | `lawyer-guide.md` (using it), `setup-checklist.md` (installing it), `hardening.md` (security model and GitHub-side enforcement). |

## One-time setup

> **Run your monitor from a private repository.** This repository is a template.
> Once it is running, the monitor commits the text of every watched document, and the
> agent writes analyses, filed as issues, that name your agreements, owners, renewal
> dates and deadlines. In a public repository anyone can read all of that. Click
> **Use this template → Create a new repository**, choose **Private**, and set up
> that copy. Do not add real watches to a public fork.

Needs someone technical, once, for about 30 minutes: repository settings, a token,
`python scripts/setup.py`, the secrets that say where alerts go, and a decision on how
the Docket is opened. Step by step, with a test at the end:
**[`docs/setup-checklist.md`](docs/setup-checklist.md)**.

Re-run `scripts/setup.py` only when you change the YAML under `agent/` (CI warns
when the deployed agent has fallen behind those files). Adding watches never needs it.

## What an alert looks like

Material and substantive changes produce a GitHub issue (label `amendment-alert`),
forwarded to Slack/email, plus a committed `alerts/<id>/<run>/analysis.md` containing:

- **What changed** — summary with the decisive before/after excerpts, linked diff.
- **Severity & categories** — e.g. `material` / `subprocessor_change`,
  `data_use_ai_training`.
- **Exposure** — which executed agreements incorporate the document, on which side of
  the table, via which clause, who owns each, and any upcoming renewal (leverage).
- **Clocks** — for each applicable right: what starts the window (`notice` vs
  `posting`), a **conservative deadline** and a latest-plausible one, the basis in
  words, the remedy verbatim, and the caveats.
- **Recommended next steps** — ordered: review diff against the executed agreement,
  pin down the actual trigger date, calendar the conservative deadline, draft the
  objection if warranted, notify the owner.

Administrative/cosmetic changes are snapshotted and noted in the run report without an
issue. Three failed checks in a row raise a watch-health alert — a terms URL that
quietly moves is itself a change-management red flag.

## Clock semantics (read this once)

Detection by this monitor is **not** contractual notice. Windows that run from
*notice* may already be running when a change is detected; windows that run from
*posting* are dated from the best available evidence (the page's own effective date,
the counterparty changelog, else the interval between snapshots). Alerts therefore
always show a conservative deadline and state the assumption behind it. Calendar the
conservative one.

Deadlines are computed by `scripts/clocks.py`, not by the model:

- **Runs from posting** — the change appeared between the last daily check that still
  saw the old text and the check that detected it. The conservative deadline counts
  from the first of those days, the latest-plausible from the second.
- **Runs from notice** — counted from the notice you logged with the form. If none
  is logged, the alert says so and asks you to check: the window may already be
  running, or may not have started. A notice logged after the heads-up is picked up
  by the review if it has not run yet; an alert that was already filed is not
  re-dated — the pull request that logs the notice states the deadline counted from it.
- Counting is trigger date + N calendar days. Contracts differ (business days,
  day-after-receipt); every alert carries that caveat.

## Operations

```bash
python scripts/check.py run --no-prune          # check everything now, locally (add --handoff to queue changes)
python scripts/check.py pending --no-prune      # what is waiting for review
python scripts/dashboard.py --open              # build the Docket and open it (--demo for example data)
python scripts/notify.py --dry-run digest       # print the weekly digest
python scripts/run_now.py                       # fire a review session and follow it live
python scripts/validate_register.py             # lint the register
pip install -r requirements-dev.txt
python -m unittest discover tests
ruff check scripts tests && ruff format --check scripts tests && mypy
```

CI (`.github/workflows/ci.yml`) runs the register lint, the tests on Python 3.10 and
3.13, ruff and mypy on every push and pull request. Both the daily check and the
agent use the repository's **default branch**, so treat a red default branch as an
outage.

### Snapshot comparability

Every snapshot's `.meta.json` records how its text was produced: the normalizer
version, the charset, the selector, the fetch pipeline (`curl` or `browser`), the
browser build (`renderer`) and, for PDFs, the pinned `pypdf` version. Two hashes are
only compared when all of those match; otherwise the change is handed to the agent as
`pipeline_changed`, which re-baselines after confirming the text is substantively the
same. So you can change `scripts/normalize.py` (bump `NORMALIZER_VERSION`), add a
selector, switch a watch to `fetch: rendered`, or bump `pypdf` / `playwright` without
every watch lighting up as amended.

### Costs

A quiet day uses GitHub Actions minutes only. Each review session is capped by the
deployment budget (`agent/deployment.yaml`, default $15/run); a session that hits the
cap pauses rather than overspending, and its handoff stays queued for the next one.

### Known limits

- Pages behind a login cannot be watched.
- Some sites block datacenter addresses or automated browsers. Those watches fail
  loudly (watch-health alert, digest line) rather than silently; the practical
  fallback is watching the vendor's PDF or changelog URL instead.
- Scheduled workflows can start late at busy times, and GitHub disables schedules in
  public repositories with no activity for 60 days. A monitor with at least one active
  watch commits every day, which counts as activity. One with none (this template as
  published) commits nothing, so its schedule will be switched off; re-enable the
  `daily-check` workflow under *Actions* if that happens.

## Security model

Fetched pages are hostile until proven boring. The job that fetches them has no
write token and no secrets; `scripts/publish.py` accepts from it only files that fit
the monitor's lane and validates the queued work list before it becomes the agent's
roadmap; the agent has no route to the web, a hard dollar budget, and write-lane
rules, and pushes from its own machine account; a tripwire workflow opens a security
issue, notifies, and puts publishing on hold if that account touches paths outside the
lane; and the forms only ever produce pull requests a human merges.
`python scripts/setup.py --harden` applies the GitHub-side setup and `--verify` reports
it. Full detail: **`docs/hardening.md`**.

## Reporting a security issue

See [`SECURITY.md`](SECURITY.md). Please report privately rather than in a public issue.

## License

MIT — see `LICENSE`. The disclaimer under **Important** above still applies: the licence
covers the code, not the legal conclusions anyone draws from its output.
