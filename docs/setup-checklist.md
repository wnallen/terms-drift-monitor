# Setup checklist — for whoever administers the GitHub account

A lawyer has asked you to set this up. It takes about 30 minutes, once. When you are
done you send them two links and [`lawyer-guide.md`](lawyer-guide.md); they never need
a terminal.

**You need:** a GitHub organization to hold the repository (a free one is enough; step 1
says why) and owner rights on it, admin rights on this repository, Python 3.10+, an
Anthropic API key with Managed Agents (beta) access, and somewhere for alerts to go (a
Slack channel or an email account that can send).

Background, if you want it: the [README](../README.md) explains the design and
[`hardening.md`](hardening.md) the security model.

## 1. Organization and repository settings (5 min)

- [ ] **Put the repository in an organization, not a personal account.** Create one if
      you need to (*your picture → Organizations → New organization → Free*). The agent's
      fine-grained token (step 2) cannot be used on a repository where its account is only
      a collaborator, which is all it can be on a personal account's repository.
- [ ] **Make sure the repository is private.** If you are starting from the public
      template, use *Use this template → Create a new repository*, choose the
      organization as **Owner**, and choose **Private**. Once it is running, the
      repository holds the text of every watched document and the agent's analyses and
      issues: agreement names, owners, renewal dates and deadlines.
- [ ] Tick **Allow GitHub Actions to create and approve pull requests** in two places,
      in this order. The two forms need it.
  1. The **organization**: *Settings → Actions → General → Workflow permissions*. It is
     off by default in a new organization, and while it is off the repository's own
     checkbox may be greyed out.
  2. The **repository**: *Settings → Actions → General → Workflow permissions*.
- [ ] *Issues → Labels*: create **`watch-request`** and **`vendor-notice`**. The forms
      apply them.
- [ ] If the default branch is protected, allow **`github-actions[bot]`** to push to
      it (the daily check commits there) and, once you have created it in step 2, the
      agent's **machine account** (it commits its analyses there). A free organization
      cannot protect branches of a private repository at all, so there this step does
      not apply; if you relied on branch protection under a paid personal plan, the
      organization needs a paid plan to keep it.
- [ ] Invite the lawyers as collaborators with **Write** access. Forms are processed
      only for people with Write, and they need it to merge the pull request a form
      produces. One exception: if your plan lets `--harden` apply the push ruleset
      (step 2 tells you), `register/` becomes a restricted path and the people who
      merge form pull requests need **Maintain** instead.
- [ ] If a form gets no reply although the settings above are right, look at the `intake`
      run under *Actions*. If it was **skipped**, GitHub may not be reporting the person as
      a member, because organization membership is private by default. Have them set their
      own membership to **Public** (*organization → People*), then edit the issue to try
      again. Their profile will then show that they belong to the organization; the
      repository stays private.
- [ ] Pull requests opened by a form are created by GitHub Actions, and GitHub does not
      run CI on those. The form has already linted the entry; if you require status
      checks on the default branch, close and reopen the pull request to start them.

## 2. An account and a token for the reviewing agent (10 min)

The agent must not push as you: it would be indistinguishable from you, and it can push
to the scripts that later run with this repository's secrets. `hardening.md` has the
reasoning.

- [ ] Create a **machine account** (a separate GitHub user, e.g. `yourorg-terms-drift-bot`;
      one can serve all your monitor repositories). Invite it to the **organization** as a
      **Member** (*People → Invite member*), accept the invitation as that account, then
      give it **Write** access to this repository. Not Maintain, not Admin.
- [ ] Signed in as that account, create a fine-grained personal access token with the
      organization as **Resource owner**, scoped to **this repository only**, with
      **Contents: Read and write** — and nothing else (no Issues, Workflows, Pull
      requests or Administration).
      Why nothing else: with **Actions** the agent could release its own hold, with
      **Issues** it could close the SECURITY issue the hold looks for, and with **Workflows**
      it could rewrite the checks themselves. `setup.py` refuses a token that carries
      Actions or Issues; Workflows cannot be tested for, so check it here.
- [ ] As yourself, **approve that token**: *organization → Settings → Personal access
      tokens → Pending requests*. Organizations require this by default, and until it is
      approved the token cannot reach the repository. (Tokens created by an organization
      owner skip approval.)
- [ ] As yourself, create a second fine-grained token for this repository, again with the
      organization as **Resource owner**, with
      **Administration: Read and write** and **Variables: Read and write**. It is used
      once, by `--harden`, and can be deleted afterwards.

## 3. Harden, then provision the agent (5 min)

```bash
git clone <this repository> && cd <it>
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
export GITHUB_PAT=github_pat_...          # the machine account's token
export GITHUB_ADMIN_TOKEN=github_pat_...  # your admin token
python scripts/setup.py --harden          # names the machine account; applies the push ruleset if the plan allows
python scripts/setup.py                   # refuses to provision if the checks above failed
git add config/anthropic.json && git commit -m "agent ids" && git push
```

- [ ] `--harden` printed no `FAIL` line. A `warn` about the ruleset means your plan does
      not offer push rulesets; the tripwire and the publish hold still apply.
- [ ] If a `SECURITY:` issue ever appears, review the push it names and close it: the
      daily check does not publish while one is open.
- [ ] `config/anthropic.json` is committed and pushed.

Re-run `setup.py` only if you change the YAML under `agent/`, which includes merging
a newer version of this template: the agent's instructions reach the platform only
when `setup.py` runs. CI and every wake-up warn when `agent/` has moved on since the
last run (`python scripts/setup.py --drift` says the same, with no token). Adding
documents to watch never needs it.

## 4. Secrets: where alerts go (5 min)

*Settings → Secrets and variables → Actions → Secrets.*

- [ ] **`ANTHROPIC_API_KEY`** — wakes the reviewing agent when a change is found.
- [ ] One or both channels:
  - Slack: **`SLACK_WEBHOOK_URL`** (an incoming-webhook URL for the alert channel).
  - Email: **`SMTP_HOST`**, **`SMTP_PORT`**, **`SMTP_USERNAME`**, **`SMTP_PASSWORD`**,
    **`ALERT_EMAIL_FROM`**, **`ALERT_EMAIL_TO`** (comma-separated for several people).

With neither channel set, messages are only printed in the workflow log — nobody is
told anything.

## 5. Decide how the lawyers open the Docket (5 min)

The Docket is the page they will actually use. Pick one.

**Option A — a web address (recommended if acceptable).**

> Check first: on most GitHub plans a Pages site is **public even when the repository
> is private**. The page shows agreement names, owners, renewal dates, the lawyers'
> notes, and the text of each watched document. If that must stay private, you need
> private Pages (GitHub Enterprise Cloud), Option B or Option C.

- [ ] *Settings → Pages → Build and deployment → Source*: **GitHub Actions**.
- [ ] *Settings → Secrets and variables → Actions → Variables*: add
      **`DASHBOARD_PAGES`** = `true`.
- [ ] *Actions → dashboard → Run workflow*. When it finishes, the address is shown on
      the run's `deploy` job.
- [ ] Add the variable **`DASHBOARD_URL`** = that address, so Slack and email messages
      link to it.

**Option B — a file in the firm's drive that keeps itself current (about 20 min).**

Every build overwrites one `Docket.html` in a SharePoint / OneDrive library or a
Google shared drive. The desktop sync client keeps a copy on each lawyer's machine;
they bookmark that file once. Only people the drive lets into the folder can read it.
Nothing is stored in GitHub: the workflow proves who it is with a short-lived token.
Do either drive, or both. Menu names below are the vendors' and may have moved.

*SharePoint / OneDrive (Microsoft 365)*

- [ ] Create a SharePoint site only for this (e.g. *Docket*). Add the lawyers as
      **Visitors** (read-only). In the document library's versioning settings, lower
      the number of versions kept: every build is a new version of the same file.
- [ ] *Entra admin center → App registrations → New registration* (single tenant).
      Note the **Application (client) ID** and **Directory (tenant) ID**.
- [ ] In the app: *Certificates & secrets → Federated credentials → Add credential →
      GitHub Actions*. Organization and repository: this one. Entity type:
      **Branch**, and the default branch name. Do **not** create a client secret.
- [ ] In the app: *API permissions → Add → Microsoft Graph → Application permissions
      → **Sites.Selected*** → *Grant admin consent*. This grants nothing by itself.
- [ ] A SharePoint administrator gives the app **write** on that one site (Graph
      Explorer or PowerShell): `POST https://graph.microsoft.com/v1.0/sites/{site-id}/permissions`
      with `{"roles":["write"],"grantedToIdentities":[{"application":{"id":"<client id>","displayName":"Docket delivery"}}]}`.
- [ ] Repository **variables**: `DOCKET_DRIVE` = `sharepoint`, `DOCKET_SP_TENANT_ID`,
      `DOCKET_SP_CLIENT_ID`, `DOCKET_SP_SITE` (e.g. `contoso.sharepoint.com/sites/Docket`),
      and optionally `DOCKET_SP_FOLDER` (a folder that already exists in the library).
- [ ] On each lawyer's machine: open the library in the browser → **Sync**; in File
      Explorer / Finder right-click the folder → **Always keep on this device**; open
      `Docket.html` and bookmark it.

*Google Drive (Google Workspace)*

- [ ] Create a folder in a **shared drive** (a service account cannot store files in
      an ordinary My Drive). Add the lawyers as **Viewers**. Copy the folder id from
      its address (`…/folders/<id>`).
- [ ] In a Google Cloud project enable the *Google Drive*, *IAM Service Account
      Credentials* and *Security Token Service* APIs. Create a service account (e.g.
      `docket-uploader`) with **no keys and no project roles**.
- [ ] Add the service account's email to the folder as **Contributor**.
- [ ] *IAM → Workload Identity Federation*: create a pool and an **OIDC provider**.
      Issuer `https://token.actions.githubusercontent.com`; default audience; mapping
      `google.subject = assertion.sub`; attribute condition
      `assertion.repository == 'OWNER/REPO' && assertion.ref == 'refs/heads/main' && assertion.repository_id == '<repo id>' && assertion.repository_owner_id == '<owner id>'`
      (your repository and default branch). The two numeric ids never change and are
      never reissued, so a renamed or deleted repository name that someone else
      registers later is still refused. Find them with
      `gh api repos/OWNER/REPO --jq '.id, .owner.id'`.
- [ ] On the service account, grant **Workload Identity User** to
      `principal://iam.googleapis.com/projects/<number>/locations/global/workloadIdentityPools/<pool>/subject/repo:OWNER/REPO:ref:refs/heads/main`.
- [ ] Repository **variables**: `DOCKET_DRIVE` = `gdrive` (or `sharepoint,gdrive`),
      `DOCKET_GD_PROVIDER` (`projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<provider>`),
      `DOCKET_GD_SERVICE_ACCOUNT`, `DOCKET_GD_FOLDER_ID`.
- [ ] On each lawyer's machine: install *Google Drive for desktop*; right-click the
      folder → **Offline access → Available offline**; open `Docket.html` and
      bookmark it.

*Then, for either drive*

- [ ] *Actions → dashboard → Run workflow* (from the default branch). The `deliver`
      job's summary says what was delivered, or the provider's reason it was not.
- [ ] Open the synced `Docket.html` on one machine. If the browser or the operating
      system warns that the file came from the internet, find out now, not at handover.

Slack and email messages then say "open your synced Docket.html" instead of giving a
link, since a synced file has no address everyone shares. Calendars cannot subscribe
to a local file: the lawyers import `deadlines.ics` from the same folder instead.

**Option C — no publishing.**

Every run of the `dashboard` workflow attaches the page as an artifact named `docket`.
Show the lawyers once: *Actions → dashboard → latest run → Artifacts → docket*,
unzip, open `index.html`. It works offline; day counts stay correct, but the content is
as of the build, so they should fetch a fresh copy when an alert arrives. There is no
calendar subscription this way — they import the calendar file instead.

## 6. Prove it works (5 min)

- [ ] *Issues → New issue → Watch a document*. Use a real public terms page. A comment
      with a pull request link should appear within a minute. Merge it.
- [ ] *Actions → daily-check → Run workflow*. It should finish green and commit a
      first snapshot ("baseline").
- [ ] Open the Docket (after the `dashboard` workflow finishes). The document appears
      under **Documents** as *Watching*.
- [ ] Prove the whole path once, not only the channel: run a drill (`docs/drill.md`). It simulates a
      change on a generated page and should end in a heads-up and an alert issue.
- [ ] Check the alert channel works: *Actions → test-notice → Run workflow*. A test
      message should arrive within a minute. It uses the secrets as GitHub holds them,
      which a local run cannot check. (Email is sent with STARTTLS: use port 587, not 465.)

To show the lawyers what a busy docket looks like before there is real data:

```bash
python scripts/dashboard.py --demo --open
```

## 7. Hand over

Send the lawyers:

- [ ] The **Docket** address (or, for Option B, check their bookmark opens the synced
      file; for Option C, the instructions).
- [ ] The **repository** address.
- [ ] [`docs/lawyer-guide.md`](lawyer-guide.md).

## Keeping it healthy

| Signal | Meaning | Do |
|---|---|---|
| Monday digest stops | The daily check is not running, or has nowhere to send (no channel configured — the run then carries a yellow warning). Nothing else will tell you: there is no separate watchdog, so the Monday digest is the heartbeat. | *Actions → daily-check*: re-enable, run it. *Actions → test-notice*: check delivery. |
| The run log says **On hold** | The hold (`hardening.md`) stopped publishing: a SECURITY issue is open, the default branch's history was rewritten, or a push asked GitHub to skip workflows. | Review what it names. Close the SECURITY issue, or run *daily-check* by hand with **reviewed** ticked. |
| A yellow warning "NO REVIEW WILL START" | A change was detected and announced, but the agent is not set up (no `ANTHROPIC_API_KEY` secret or no `config/anthropic.json`). | Finish steps 2–3. The change stays queued and is picked up then. |
| "today's check FAILED" message | The check or the publish step failed. | Open the run log linked in the message. |
| A document shows **unreadable** | The page moved, needs JavaScript, or blocks datacenter addresses. | The alert says which. Set `document.fetch: rendered` or `document.selector` in `register/watch-register.yaml`, or watch the vendor's PDF instead. |
| An issue labelled `security` | A commit attributed to the agent touched files outside its lane. | Read `hardening.md`; review and revert before the next run. |
| The `dashboard` workflow is red at `deliver` | The drive copy was not updated; the lawyers are reading the last good build. After 36 hours their page says so in red. | Open the job summary: it gives the provider's reason (most often the federated credential no longer matches the repository or branch name, or the site/folder grant was removed). |
| A red default branch in CI | Both the daily check and the agent run from the default branch. | Treat as an outage. |

Costs: a quiet day uses Actions minutes only. Each review session is capped at $15
(`agent/deployment.yaml`).
