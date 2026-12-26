# Drill: test the monitor end to end

A new deployment can show that it fetches pages, takes snapshots and reports
"unchanged". The other half — the diff, the queue, the publish gate, the
heads-up, the review and the alert issue — only runs when a vendor edits a
page, which may be months away. A drill makes it happen on demand.

## How it works

A drill watch is a register entry with `document.fetch: drill`. It is never
fetched. The daily check builds its page with `scripts/drill.py` and sends it
through the same normalizer, snapshot, diff, handoff and publish code as every
real watch.

| Run | What the drill watch does |
|---|---|
| Ordinary daily check | Rebuilds the revision already on file: `unchanged`. The first run takes the baseline. |
| Drill run | Builds the next revision: `changed`. The notice clause and the subprocessor list differ, so there is something to review. |
| Ordinary run afterwards | `unchanged` again, at the new revision. No second alert. |

Nothing touches a real vendor's snapshots or alerts. The watch's counterparty
is `DRILL (monitor self-test, not a real vendor)`, and that name is what the
heads-up, the alert issue title and the Docket show.

## Run a drill

1. In `register/watch-register.yaml`, set the `monitor-drill` entry to
   `status: active` and put a real person in `owner`. Merge it.
2. Let one daily check run (or start `daily-check` by hand) so the baseline is
   taken. A drill run with no baseline takes it and says so; run it again.
3. *Actions → daily-check → Run workflow*, tick **drill**, run.

## What you should see

- [ ] The run summary ends with `drill: monitor-drill — simulated change queued`.
- [ ] A commit `monitor: daily check … — 1 new snapshot(s)` adds a snapshot,
      `alerts/monitor-drill/<run>/diff.md` and `runs/pending/<run>.json`.
- [ ] The heads-up arrives on Slack or email, headed `CHANGE DETECTED — DRILL …`.
- [ ] The reviewing agent starts, and an alert issue for the drill is filed.
- [ ] The Docket shows the drill alert with its deadlines.

A step that does not happen is the finding: the run log of `daily-check` says
which step was skipped and why (no channel configured, no agent set up).

## Afterwards

Close the alert issue: the next run moves the alert to closed. Leave the watch
active to keep a daily proof that the snapshot path works, or set it back to
`status: example` to stop checking it.

From a clone, `python scripts/check.py run --drill --only monitor-drill` does
the detection half without the workflow.
