# Terms Drift Monitor — the lawyer's guide

One page. No code, no terminal. If the tool is not set up yet, hand
[`setup-checklist.md`](setup-checklist.md) to whoever looks after your GitHub account
and come back when they send you two links.

> Everything this tool produces is a **draft for attorney review** — not legal advice.
> Using it creates no attorney-client relationship with its author, and it is not a
> substitute for your own deadline calendar: check every date against the executed
> agreement.
> The full disclaimer is in the [README](../README.md#important).

## What it does

Your contracts incorporate documents that live on a vendor's website: a DPA, a
subprocessor list, an SLA, AI terms. The vendor can change them. Your right to object
usually expires a fixed number of days later.

This tool reads each of those pages every day, keeps every version, and tells you when
one changes — with the deadline, who is exposed, and a redline.

## The two links you need

| Link | What it is | Ask your administrator for |
|---|---|---|
| **The Docket** | One page showing everything: open deadlines, every document, redlines, calendar. | "The Docket address" — or, if your firm keeps it in a shared drive, the `Docket.html` file in that synced folder. It updates itself; open the same file every time. |
| **The repository** | Where the two forms and the alerts live (GitHub). | "The repository address", and an invitation to it |

Bookmark both.

## The three things you do

### 1. Tell it what to watch

For each online document an executed agreement points to:

1. Open the Docket → **Toolkit** → paste the link under **Watch a link** → **Open the
   form, filled in**. (Or, in the repository: *Issues → New issue → Watch a document*.)
2. Fill in the form **from the executed agreement**: which agreement incorporates the
   document, who owns it, how many days you have to object, and whether that period
   runs from *notice* or from *posting*. Leave blank what you don't know.
3. Submit. Within a minute a reply appears with a link to a *pull request* — a proposed
   change. Open it and press **Merge**. Nothing is watched until you do.

The next morning's check records the starting version. From then on, changes are caught.

**Faster:** in the Toolkit, drag the **Watch this page** button to your browser's
bookmarks bar. On any vendor's terms page, click it and the form opens with the link
already filled in.

### 2. Log a vendor's notice when one arrives

When a vendor formally tells you about a change (email, portal message, letter), log
it: *Issues → New issue → Log a vendor notice*, or the **Log a notice** button on the
document's page in the Docket. Give the date it reached you. Merge the pull request.

This matters because many windows run **from notice**. The tool seeing a change on a
website is not notice. Until you log the real one, the tool can only estimate.

### 3. Act on an alert

You will get a message in Slack or email. Open the Docket (or the link in the message).

![A matter on the Docket](img/matter.png)

Reading a matter, top to bottom:

- **The box on the left** — days left to act, on the cautious reading. Red means a
  week or less, or already past.
- **The label** — `material` (rights, risk or data handling changed), `substantive`
  (real wording change, limited effect), or `unclassified` (seen this morning, not yet
  reviewed — it may turn out to be cosmetic).
- **Act by…** — the date to put in your calendar. See *Two dates* below.
- **The rights** — each objection or termination right recorded for this document,
  with its clause, so you can see which one applies to what changed.
- **The agreements** — which executed agreements are exposed and who owns each. A
  renewal inside 90 days is flagged as leverage.
- **A yellow note**, if present — a window runs from notice and you have not logged
  one. Check your inbox and the vendor portal, then log it.

Then:

1. Press **Redline** and read what actually changed, against the executed agreement.
2. Press **Analysis** for the reviewing agent's write-up. Treat it as a first draft.
3. Press **Add to calendar** (or subscribe once — see below).
4. Decide: object, accept, or escalate. **Objection skeleton** gives you a starting
   letter with the clause and dates filled in; every word needs your review.
5. When dealt with, open **Issue** and close it. That clears the matter from the Docket.

![Redlining two versions](img/redline.png)

## Two dates, and why

The tool checks once a day, so it knows a change appeared *between* two checks, not
the exact moment.

- **Conservative** — assumes the change was posted at the earliest possible moment.
  **Calendar this one.**
- **Latest plausible** — assumes it was posted just before the tool noticed.

When a window runs from notice and you have logged the notice, there is only one date:
notice date plus the window.

Both are counted as trigger date plus calendar days. Your contract may count
differently (business days, the day after receipt). Check.

## What arrives in Slack or email

| Message | When | What to do |
|---|---|---|
| **Heads-up** | Minutes after a change is seen. Says *unclassified*. | Note the deadline. Check for a vendor notice. |
| **Alert** | Once reviewed and found material or substantive. | Open it and work through the five steps above. |
| **Weekly digest** | Mondays. | Skim. **If it stops arriving, the tool has stopped** — tell your administrator. |
| **Failure notice** | A daily check failed. | Forward to your administrator. |

## Get deadlines into your own calendar

Docket → **Calendar** → **Subscribe**. Deadlines and renewals then appear in Outlook or
Google Calendar and stay current, with reminders seven and two days ahead. (If there is
no Subscribe button, use **Get the calendar file** and import it; re-import after a new
alert.)

## Worth doing once a month

- Docket → **Toolkit** → **Gaps in the register**: documents with no agreement, no
  owner, or no right recorded. An alert on those will be less useful.
- Docket → **Exposure** → **Coverage**: an empty cell is a question — does that vendor
  have a subprocessor list or AI terms you are not watching?

## What it cannot do

- Watch a page behind a login.
- Read a page that blocks automated readers. It tells you (`unreadable`) rather than
  staying silent. The usual fix is to watch the vendor's PDF instead.
- Give contractual notice, or tell you a deadline for certain. It gives you dates and
  the assumptions behind them.
- Decide whether a change matters to you. The severity label is a model's judgment,
  which is why you get the heads-up and the redline for *every* change.

## If something looks wrong

| You see | It means | Do |
|---|---|---|
| The Docket says "Nothing is being watched yet" | No document has been added and merged. | Step 1 above. |
| "The daily check last ran … ago" in red | The daily check has stopped. | Tell your administrator. |
| A document marked **unreadable** | The page moved, or blocks the tool. It is **not being monitored**. | Open the link yourself; tell your administrator. |
| No reply on a form after a few minutes | The form could not be processed. | Check the issue for a comment explaining why; fix and edit the issue. |
| A deadline that looks wrong | The register has the wrong window or trigger. | Tell your administrator what the contract says. |
