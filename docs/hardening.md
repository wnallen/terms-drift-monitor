# Hardening guide

The monitor ingests untrusted third-party content (counterparty legal pages) and
ends by pushing to this repository and messaging people. The controls below assume
that content is hostile until proven boring, and are arranged so that **no single
process both touches a hostile page and holds a credential or a model.**

## The three compartments

| Compartment | Touches hostile pages? | Holds credentials? | Has a model? |
|---|---|---|---|
| `daily-check` → **check** job | **Yes** — curl, and a headless browser for `fetch: rendered` watches | No write token, no secrets (`permissions: contents: read`, `persist-credentials: false`) | No |
| `daily-check` → **publish** job | No — only the check job's output files, through `scripts/publish.py` | `GITHUB_TOKEN` (contents: write), notification secrets, `ANTHROPIC_API_KEY` | No |
| **Reviewing agent** (Managed Agents session) | Only as committed text: snapshots, diffs, changelog captures | Machine-account PAT injected at egress by Anthropic's git proxy, never present in the sandbox | **Yes** |

## What is enforced

| Layer | Control |
|---|---|
| Fetch isolation | Pages are fetched in a job with nothing to steal and nothing to push with. A browser exploit or a parser bug lands in a throwaway runner. |
| The publish gate | `scripts/publish.py adopt` copies from the check job **only** `snapshots/<id>/<ts>.md|.meta.json`, `alerts/<id>/<ts>/diff.md|changelog.md` and `runs/pending/<ts>.json`, for watch ids that exist in the register. It refuses symlinks (in the input, and anywhere on the path it would write to), oversized files, anything else (a script, a workflow), and any overwrite of an existing snapshot or alert diff; it validates the queued work list field by field (known ids, expected statuses, paths inside the watch's own records, no unknown keys, timestamps that parse as timestamps, notes only from the checker's fixed sentences, a capped one-line error — the one field that still carries text the fetch job chose, up to 300 printable characters) and then **rebuilds** it — register fields, the "last seen unchanged" time and the whole clock table are re-derived in the publish job from the register, the notice log and the committed state, so a compromised fetch job cannot move a deadline later or hand the agent more than that one capped line; and it merges only the checker-owned fields of the state file, each checked for shape and range — alert bookkeeping can never be forged from the fetch side. Adoption is all or nothing: if anything is refused, no file is written and the state is left alone, so a refused work list cannot leave its snapshots recorded as already seen (the next check detects the change again). Any refusal fails the workflow and raises the failure notice: treat it as a security event. |
| Agent egress | `limited` deny-by-default networking with `allowed_hosts` = github.com and api.github.com only. `web_fetch` and `web_search` are disabled. The agent cannot reach a counterparty site. This narrows where data can go; it does not close it: GitHub itself and the package registries (`allow_package_managers`) are reachable, so see *Residual risks*. |
| Tool permissions | The agent toolset runs with `permission_policy: always_allow`: a triggered session has no client attached, so an approval pause would stall it. Compensating controls: no web egress, the per-run budget, the write-lane rules, and the tripwire below. |
| Determinism | Normalization, hashing, diffing and deadline arithmetic are scripts with tests. The model cannot "re-normalize" its way into a fake diff or reason its way to a later deadline: it receives the dates and may only move one earlier on quoted evidence. |
| Work-list hygiene | The work list carries register fields, statuses, hashes, paths and the monitor's own timestamps — never page text. Page text reaches the model only inside files it is told to treat as data. |
| Notifications | Slack/email messages are built from the register and the monitor's own records; page text is never included (at most a link to the diff), and neither is the fetch job's error string for an unreadable document (the message links to the queued record instead). The weekly digest and the Docket show an alert's severity, deadline and issue link only when they are a known severity, a real date and an issue in this repository — the state file is in the agent's write lane, so those fields are checked again where they are displayed. The classified alert forwards only the issue **title**, which `scripts/file_alerts.py` builds from register fields, a checked severity and a checked date; the sender still makes any link, address or mention in a title inert. Slack markup is escaped. |
| Intake | One stated exception to the compartments: when a watch is submitted, the intake job (which holds a write token) makes a single plain GET of the submitted URL and parses it with Python's standard HTML parser to report whether the page is readable — no browser, no PDF parser, html only. The forms are processed only for issues opened by repository collaborators — and not when the machine account opened or edited the issue — values are validated and written through a YAML serializer (never pasted into the file), the whole register is re-linted, and the result is a pull request a human merges. Issue text is passed to scripts through environment variables and files, never interpolated into shell. |
| The Docket | `scripts/dashboard.py` reads the same committed files in a job with `contents: read` and no secrets, and no model. Snapshot text, analyses and run reports are embedded as JSON with `<`, `>` and `&` escaped, so page text cannot close the data block; the page builds its DOM with text nodes only, accepts only `https:` links, and ships a Content-Security-Policy of `default-src 'none'` — a watched page cannot make it run, load or send anything. The calendar feed is built from register fields and the monitor's own dates. Publishing to Pages is opt-in (`DASHBOARD_PAGES`) because a Pages site is usually public: see the README. |
| Drive delivery | Opt-in (`DOCKET_DRIVE`). `scripts/deliver.py` runs in its own `deliver` job, after `build` and apart from it: it never fetches a page, has no repository write access and installs no packages. **No credential is stored.** GitHub issues the job a short-lived OIDC token; Entra / Google exchange it for a drive token only when the token's subject is this repository's default branch, so a run from another branch or a fork is refused by the identity provider, not by a check in this repository. The drive-side grant is one SharePoint site (`Sites.Selected`) or one shared-drive folder. The script uploads two fixed file names, refuses an `index.html` that is not a built Docket, contacts only the identity and drive hosts it lists, over https, and follows no redirects; errors print the provider's error code, never a token. |
| Spend | Hard dollar budget per agent session ($15 default). Quiet days start no session at all. |
| Instructions | Agent system prompt + skill declare fetched content untrusted-data-only and confine writes to `alerts/`, `runs/` and the alert lists in `watch-state.json`. Useful, but prompts are not a security boundary — hence the next section. |
| Alert issues | The reviewing agent files no issue and needs no Issues permission: its token is applied to git clone and push only. `.github/workflows/file-alerts.yml` files the issue with the workflow's own token after the hold has vouched for the commit, and runs the copy of `scripts/file_alerts.py` from that commit. The title is built from the register plus a severity and a date that are checked again; an alert whose id names no watch in the register is skipped; the body is the committed `analysis.md` (a symlink is not followed). An issue is reused only if the workflow itself opened it, and one run opens at most 20. The notice carries titles and links only. |
| Tripwire | `.github/workflows/protected-paths-guard.yml` opens a security issue and fails the push check when a monitor-attributed commit touches anything outside the write lane (an allowlist, so a new top-level file trips it too). A push too large to read in full (over 500 commits, or a commit with over 3,000 changed files) is treated as outside the lane. When it trips it also posts to Slack / email itself, with fixed text and without checking out the repository (the issue alone would not: events raised with the workflow token start no other workflow). A force-push to the default branch by the monitor is flagged as such (a rewind removes commits and adds none), and a commit that cannot be read is treated as outside the lane. Detection only: commit authorship is spoofable. (Pushes made with the workflow's own `GITHUB_TOKEN` do not trigger other workflows, so the tripwire covers the agent's PAT pushes — which is where the model is.) The tripwire is started by the push it examines, so a push that starts no workflow (`[skip ci]` in the commit message) never reaches it: the hold below covers that from the other side. |
| Code gate | `.github/workflows/ci.yml` runs the register lint, tests, ruff and mypy on every push; the daily check and the agent both use the default branch, so this is what keeps a broken normalizer out of production. |
| Supply chain | Actions are pinned by commit SHA; jobs that hold a token or secrets install from hash-locked files (`requirements-lock.txt`, `requirements-yaml-lock.txt`) with `pip --require-hashes` as does the fetch job for PyYAML and the headless browser (`requirements-render-lock.txt`), and run inline Python with `-I` so the repository root is never an import path; `pypdf` and `playwright` are pinned because a bump changes extracted text (and re-baselines watches); Dependabot proposes updates, with those two excluded from grouped auto-bumps. |

## The agent's write path

The agent's token can push to the default branch — the same branch each session mounts,
and the branch whose `scripts/` the publish job runs with the repository's secrets.
Injected instructions that survive to a push could rewrite those scripts. Four controls
stand in the way; `python scripts/setup.py --verify` reports which are in place, and
`setup.py` refuses to provision an agent whose token fails the first.

| Control | Needs | What it does |
|---|---|---|
| **Machine account** | A separate GitHub user with Write access; the agent's token issued from it (Contents R/W only — no Issues, Workflows, Pull requests or Administration) | Makes the agent's pushes attributable to a server-verified identity. Without Workflows permission the token cannot change any file under `.github/workflows/`. |
| **`MONITOR_ACTORS`** | Repository variable naming that account (`setup.py --harden` sets it) | The tripwire keys on the verified pusher instead of spoofable commit metadata; the publish hold ignores a SECURITY issue the account closed itself; the intake job will not run for it. |
| **Tripwire + hold** | Nothing — ships in the workflows | A push by the monitor that touches anything outside the lane opens a `SECURITY:` issue and posts to Slack / email. Separately, `.github/workflows/hold.yml` runs before the publish job and before the Docket build (and with it drive delivery and Pages), checks out nothing, and stops them when: a SECURITY issue is open, or was closed by the monitor's own account; the default branch's history was rewritten since the last fully successful daily check; or a commit since then asked GitHub to skip workflows. It waits for a tripwire run still in progress, and the jobs behind it run exactly the commit it vouched for, not whatever the branch has become. The hold recognises the issue by its creator — the workflow's own identity — and by the title it was created with, so retitling or unlabelling it does not lift the hold (a retitle is recorded in the issue's history, which cannot be edited). Alert issues from `file-alerts.yml` share that creator and are told apart the same way: an open alert holds nothing. Release: close the issue once you have reviewed the push; for rewritten history or a skipped push, run `daily-check` by hand with **reviewed** ticked (starting a workflow by hand needs Actions write, which the agent's token lacks). |
| **Push ruleset** | A plan that offers push rulesets (see below); `setup.py --harden` applies `agent/ruleset.json` | GitHub itself rejects a push from the machine account that touches a path outside the lane. |

Notifications that must get out — the tripwire's, the failure alarm and the classified
alert — are sent by `.github/workflows/send-notice.yml`, which checks out nothing and
runs no repository code. After this, the only job that runs `scripts/` with secrets is
`publish`, and it runs only the commit the hold vouched for.

### Standard setup (~10 minutes, once per repository)

1. **Create a machine account** (e.g. `yourorg-terms-drift-bot`; one account can serve
   every monitor repository you run). The repository must belong to an organization:
   invite the account to it as a **Member**, not an Owner, then give it **Write** on the
   repository. A fine-grained PAT cannot be used on a repository where its account is
   only a collaborator, so this does not work from a personal account's repository.
2. From that account, issue a fine-grained PAT with the organization as resource owner,
   for this repository only: Contents R/W, nothing else (the agent files no issues:
   `file-alerts.yml` does, with the workflow's own token). An organization
   owner then approves it (*organization → Settings → Personal access tokens → Pending
   requests*); approval is required by default.
3. With an admin's token as well (same resource owner), run:

   ```bash
   export GITHUB_PAT=github_pat_...          # the machine account's
   export GITHUB_ADMIN_TOKEN=github_pat_...  # yours: Administration R/W, Variables R/W
   python scripts/setup.py --harden
   python scripts/setup.py                   # provisions; refuses if the checks fail
   ```

`--harden` sets `MONITOR_ACTORS` and applies the ruleset. Where GitHub refuses the
ruleset it says so and carries on: the other three controls do not depend on it.

### Strict mode: when no machine account is configured

If `MONITOR_ACTORS` is empty and an agent is deployed (`config/anthropic.json` exists),
the agent is pushing as a person and cannot be told apart from them. The tripwire then
flags **every** direct push to the default branch that changes files outside the lane,
unless the commit came through a merged pull request. If you pushed it yourself, close
the issue. This is deliberately noisy: it is the price of not having the machine
account, and it stops once `MONITOR_ACTORS` is set. Note that without a machine account
the agent's token may be able to close the issue (if it carries Issues write), so strict mode is detection
with a notice, not a hold you can rely on.

### The push ruleset

`agent/ruleset.json` restricts every tracked path outside the lane. Its bypass list is
the repository Admin and Maintain roles and the GitHub Actions app (which commits
`snapshots/`), so people who merge pull requests need Maintain or Admin and the machine
account must have Write only. The list is a denylist: a *new* top-level file is not
covered, which is why no workflow imports from the repository root and the tripwire
flags everything outside the lane.

Availability: GitHub offers push rulesets (file path restrictions) for private and
internal repositories on paid organization plans. A private repository in a free
organization is refused — `--harden` reports that. If your
monitors live in one organization on Enterprise, a single organization-level ruleset
targeting them covers every repository with no per-repository step; `--verify` counts
it. The role and app ids in the bypass list are GitHub's built-in ones; check the
ruleset's bypass list in the UI after the first `--harden`.

### What each plan gets

| | Free private repository | Plan with push rulesets (or a public repository) |
|---|---|---|
| Machine account, `MONITOR_ACTORS` | Yes | Yes |
| Tripwire and hold | Yes | Yes |
| GitHub rejects an out-of-lane push outright | **No** — the push lands, is reported, and the hold stops it being run | Yes |

Most monitors run from a free private repository, so for most the tripwire and the hold
are the whole defence of `scripts/`. They are detection plus a stop, not prevention: a
changed script sits on the default branch until a person reverts it.

### What remains

- The hold reads the branch as it is when a run starts. A script pushed afterwards is
  not run by that run (the publish job stops if anything outside the lane moved under
  it) and is caught by the next run's hold, or by the tripwire's issue, whichever comes
  first.
- The hold measures from the last daily check that ran to the end. Until the first one
  has, there is nothing to compare with and only the SECURITY-issue check applies.
- A person can lift the hold on rewritten history or a skipped push with one click
  (**reviewed**). It is a prompt to look, not proof that anyone did.
- The reviewing agent itself mounts the default branch: a changed `scripts/check.py`
  or skill is what the next *session* runs, whatever the hold does for the workflows.
  The tripwire's notice is what tells you; the ruleset is what prevents it.
- The headless browser refuses a page whose redirect chain passes through `http`, but
  only after the plaintext request has been sent: the response is discarded, the request
  is not prevented. The curl path never sends it.

## Secrets

All live in *Settings → Secrets and variables → Actions* and are read only by the
publish job and by `send-notice.yml` (the tripwire's notice, the failure alarm and the
classified alert, none of which run repository code) — never by the job that fetches pages.

- `ANTHROPIC_API_KEY` — used only to start a review session (`scripts/run_now.py`).
  Scope the key to a workspace that holds just this agent.
- `SLACK_WEBHOOK_URL` — an incoming-webhook URL can post to one channel and nothing
  else, which is the right amount of power for an alert channel.
- `SMTP_*`, `ALERT_EMAIL_*` — use an app password or a send-only credential.

Delivering the Docket to a drive adds **no secret**. The `DOCKET_*` values are
repository *variables* (tenant, application, site and folder identifiers), useless
without an identity token GitHub issues only to this repository's workflows. What to
guard instead is the trust on the other side: the federated credential (Entra) or
the provider's attribute condition (Google) must name this repository **and** its
default branch. A subject that names only the repository would let a workflow on any
branch write to the drive. On Google, also pin the numeric `repository_id` and
`repository_owner_id` (names can be re-registered; ids cannot).

Because that trust follows the default branch, anything that can push there can change
`scripts/deliver.py` and write to the drive. Put the push ruleset described above in place
**before** setting `DOCKET_DRIVE`.

Once delivered, the page lives in the drive: its sharing settings, retention and
version history are that drive's, not this repository's. The page carries the
register and the text of every watched document.

## Egress

If a manual run (`python scripts/run_now.py`) shows `git push`
failing under `limited` networking, the git proxy route isn't covered by the current
allowlist in your project's configuration — temporarily set
`agent/environment.yaml` networking back to `type: unrestricted`, re-run setup,
and verify; then re-tighten and confirm which host was missing. Keep
`allow_package_managers: true` (the session installs `pyyaml` for `scripts/check.py`).

## Residual risks, stated plainly

- **Text the normalizer drops is not monitored.** `<aside>`, `<form>`, `<label>`,
  `<button>`, `<nav>` and similar are treated as page furniture. An element left
  unclosed no longer swallows what follows (its text is kept), and text dropped inside
  the document region is counted in each snapshot's meta (`dropped_region_chars`) and
  flagged in the work list and on the Docket when it is large — but a short term placed
  inside such an element is still not hashed. Point `document.selector` at the element
  that holds the terms.

- **The agent's egress allowlist is not an exfiltration barrier.** `github.com`,
  `api.github.com` and the package registries are reachable from the session. Injected
  instructions that carried their own credential could push the register to another
  GitHub repository or gist, or publish it as a package. Whether Anthropic's git proxy
  restricts pushes to the mounted repository is not something this repository can
  verify. To narrow it, provide PyYAML in the environment some other way and set
  `allow_package_managers: false` in `agent/environment.yaml`.

- **Classification is a model judgment.** A material change could be classified
  cosmetic. That is why the heads-up fires on *every* detected change before any
  model sees it, with the deadlines, and why every diff is committed for review.
- **A page the monitor cannot read is not monitored.** Blocks, logins and consent
  walls surface as failures (watch-health alert, digest), never as "no change".
- **Issue bodies quote counterparty text.** If any downstream automation reads
  `amendment-alert` issues, treat their content as untrusted data.
