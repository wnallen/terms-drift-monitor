# Security policy

Terms Drift Monitor fetches third-party web pages and hands what changed to an
autonomous agent, so we treat those pages as hostile input. The threat model and the
controls are in [`docs/hardening.md`](docs/hardening.md).

## Reporting a vulnerability

Please **do not open a public issue.** Report it privately through GitHub's
*Security → Report a vulnerability* (private vulnerability reporting) on this
repository.

We are especially interested in:

- a watched page, PDF or changelog that can make the agent act outside its write lane
  (`snapshots/`, `alerts/`, `runs/`, `register/watch-state.json`), or reach the network
- a way for the fetching job's output to get past `scripts/publish.py` into a commit
- anything that makes a deadline come out later than the contract allows, or makes a
  change go unreported
- workflows that let someone without write access change what is watched or trigger
  notifications

Include steps to reproduce and, if you can, a minimal page or register entry that
triggers it.

## Scope

This covers the code in this repository. Your own deployment (tokens, secrets, Pages
visibility, repository privacy) is yours to configure; `docs/setup-checklist.md` and
`docs/hardening.md` describe the recommended setup.
