#!/usr/bin/env python3
"""Turn a filled-in GitHub issue form into a register change — the no-code front door.

Two forms (.github/ISSUE_TEMPLATE/):

  add-watch     "Watch a document"      -> a new entry in register/watch-register.yaml
  log-notice    "Log a vendor notice"   -> a new entry in register/notice-log.yaml

The intake workflow runs this script on the issue body and opens a pull
request with the result; a human merges it. Nothing is activated without that
merge, and only repository collaborators' issues are processed.

Usage:
    python3 scripts/intake.py add-watch  --body FILE [--out-dir DIR] [--no-probe]
    python3 scripts/intake.py log-notice --body FILE [--out-dir DIR]

Writes the register change in place and, in --out-dir, `title.txt` and
`body.md` for the pull request. On a problem the form's author can fix, exits
1 and writes the explanation to `error.md` instead, changing nothing.

The issue body is user input: every value is validated, written through a
YAML serializer (never pasted), and the whole register is re-linted.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import textwrap
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
import clocks
from registerlib import ROOT, load_register
from validate_register import ID_RE, lint_report

SELECTOR_FIELD = "page element that holds the terms (optional)"
BLANK = {"", "_no response_", "none", "n/a"}
MAX_FIELD = 2000


class IntakeError(Exception):
    """A problem the person who filled in the form can fix."""


def parse_form(body: str) -> dict[str, str]:
    """{heading: answer} from an issue-form body ('### Heading' blocks). Blank answers are dropped."""
    out: dict[str, str] = {}
    for m in re.finditer(r"^### +(.+?)\s*\n(.*?)(?=^### |\Z)", body.replace("\r\n", "\n"), re.S | re.M):
        value = m.group(2).strip()
        if value.lower() not in BLANK:
            out[m.group(1).strip().lower()] = value[:MAX_FIELD]
    return out


def code(value: str | None) -> str | None:
    """'Data processing addendum (dpa)' -> 'dpa' — dropdowns carry the register code in brackets."""
    if not value:
        return None
    m = re.search(r"\(([a-z_]+)\)\s*$", value)
    return m.group(1) if m else value.strip().lower()


def one_line(value: str | None) -> str | None:
    return " ".join(value.split()) if value else None


def parse_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise IntakeError(f"**{field}** must be a date written as YYYY-MM-DD (for example 2026-03-31).") from None


def parse_days(value: str | None, field: str) -> int | None:
    if not value:
        return None
    m = re.fullmatch(r"\s*(\d{1,4})\s*(?:days?)?\s*", value, re.I)
    if not m or int(m.group(1)) <= 0:
        raise IntakeError(f"**{field}** must be a whole number of days (for example 30).")
    return int(m.group(1))


def slug(text: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", text.lower())).strip("-")


def new_id(counterparty: str, doc_type: str, taken: set[str]) -> str:
    base = f"{slug(counterparty)[:40].strip('-') or 'watch'}-{slug(doc_type) or 'other'}"[:60].strip("-")
    candidate, n = base, 2
    while candidate in taken or not ID_RE.match(candidate):
        candidate, n = f"{base[:56]}-{n}", n + 1
    return candidate


def right(form: dict[str, str], prefix: str) -> dict[str, Any] | None:
    days = parse_days(form.get(f"{prefix}: how many days do we have?"), f"{prefix}: how many days")
    if days is None:
        return None
    runs_from = code(form.get(f"{prefix}: what starts the clock?"))
    method = code(form.get(f"{prefix}: how are we told?"))
    if runs_from not in ("notice", "posting") or method not in ("email", "portal", "posting_only", "none"):
        raise IntakeError(
            f"**{prefix}**: when you give a number of days, also choose what starts the clock and how we are told."
        )
    out: dict[str, Any] = {"required": method != "none", "method": method}
    if form.get(f"{prefix}: clause"):
        out["clause"] = one_line(form[f"{prefix}: clause"])
    out.update(window_days=days, runs_from=runs_from)
    if form.get(f"{prefix}: what can we do about it?"):
        out["remedy"] = one_line(form[f"{prefix}: what can we do about it?"])
    return out


def append_yaml(path: Path, list_key: str, entry: dict[str, Any], header: str) -> None:
    """Append one entry to a top-level YAML list that is the LAST key of the file, keeping every comment.

    The entry is indented like the entries already there (a hand-edited register may put its
    dashes at the margin). If the result does not read back as the old list plus this entry,
    the file is put back as it was.
    """
    existed = path.exists()
    original = path.read_text(encoding="utf-8") if existed else header
    text = original
    block = yaml.safe_dump([entry], sort_keys=False, allow_unicode=True, width=92, default_flow_style=False)
    if re.search(rf"^{list_key}:\s*\[\s*\]\s*$", text, re.M):
        text = re.sub(rf"^{list_key}:\s*\[\s*\]\s*$", f"{list_key}:", text, flags=re.M)
    key = re.search(rf"^{list_key}:[^\n]*\n", text, re.M)
    first = re.search(r"^( *)- ", text[key.end() :], re.M) if key else None
    indent = first.group(1) if first else "  "
    path.write_text(text.rstrip("\n") + "\n\n" + textwrap.indent(block, indent), encoding="utf-8")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError:
        data = None
    items = data.get(list_key) if isinstance(data, dict) else None
    if not isinstance(items, list) or not items or yaml.safe_load(block)[0] != items[-1]:
        if existed:
            path.write_text(original, encoding="utf-8")
        else:
            path.unlink()
        raise IntakeError(
            f"`{path.name}` is laid out in a way this form cannot add to safely (`{list_key}` must be its last "
            "top-level list). Nothing was changed — ask whoever maintains the repository to add the entry by hand."
        )


# --- add-watch ----------------------------------------------------------------


def build_watch(form: dict[str, str], taken: set[str]) -> dict[str, Any]:
    missing = [
        label
        for label in (
            "vendor or counterparty",
            "document title",
            "document type",
            "link to the document",
            "agreement that incorporates it",
            "which side are we on?",
        )
        if not form.get(label)
    ]
    if missing:
        raise IntakeError(
            "These fields are required and were left blank: " + ", ".join(f"**{m}**" for m in missing) + "."
        )
    counterparty = one_line(form["vendor or counterparty"]) or ""
    doc_type = code(form["document type"]) or "other"
    fmt = "pdf" if "pdf" in form.get("is it a web page or a pdf?", "").lower() else "html"
    doc: dict[str, Any] = {
        "title": one_line(form["document title"]),
        "type": doc_type,
        "url": form["link to the document"].strip(),
        "format": fmt,
    }
    if fmt == "html" and form.get(SELECTOR_FIELD):
        doc["selector"] = form[SELECTOR_FIELD].strip().strip("`")
    if form.get("vendor's own changelog page (optional)"):
        doc["change_log_url"] = form["vendor's own changelog page (optional)"].strip()
    inc: dict[str, Any] = {"agreement": one_line(form["agreement that incorporates it"])}
    executed = parse_date(form.get("date the agreement was signed"), "Date the agreement was signed")
    if executed:
        inc["executed"] = executed
    inc["our_side"] = code(form["which side are we on?"])
    if form.get("incorporation clause"):
        inc["incorporation_clause"] = one_line(form["incorporation clause"])
    renewal = parse_date(form.get("next renewal date"), "Next renewal date")
    if renewal:
        inc["renewal_date"] = renewal
    if form.get("who owns this agreement?"):
        inc["owner"] = one_line(form["who owns this agreement?"])
    rights: dict[str, Any] = {}
    for key, prefix in (("amendment_notice", "changes to the terms"), ("subprocessor_objection", "new subprocessors")):
        r = right(form, prefix)
        if r:
            rights[key] = r
    entry: dict[str, Any] = {
        "id": new_id(counterparty, doc_type, taken),
        "status": "active",
        "counterparty": counterparty,
        "document": doc,
        "incorporated_by": [inc],
    }
    if rights:
        entry["rights"] = rights
    if form.get("anything else the reviewer should know?"):
        entry["notes"] = one_line(form["anything else the reviewer should know?"])
    return entry


def quoted(value: object) -> str:
    """A form answer as it may appear in a pull request: inside a code span.

    The pull request is merged by a person, as that person. Left as markdown, an answer such as
    "Fixes #50" would close issue 50 on merge (the tripwire's SECURITY issue, say), and an
    @name would notify someone. Nothing inside a code span is a reference, a mention or a link.
    """
    return "`" + " ".join(str(value).split()).replace("`", "'") + "`"


def same_document(a: object, b: object) -> bool:
    return str(a or "").strip().rstrip("/").lower() == str(b or "").strip().rstrip("/").lower()


def add_watch(root: Path, body: str, *, probe: bool = True) -> tuple[str, str]:
    paths = check.Paths(root)
    reg = load_register(paths.register)
    taken = {str(w.get("id")) for w in reg.get("watches") or [] if isinstance(w, dict)}
    entry = build_watch(parse_form(body), taken)
    doc = entry["document"]
    for w in reg.get("watches") or []:
        if not isinstance(w, dict) or w.get("status") not in ("active", "paused"):
            continue
        if same_document(
            (w.get("document") or {}).get("url") if isinstance(w.get("document"), dict) else None, doc["url"]
        ):
            raise IntakeError(
                f"This document is already being watched as `{w.get('id')}`. One document needs one watch. "
                "If another agreement also incorporates it, ask whoever maintains the repository to add that "
                f"agreement under `incorporated_by` for `{w.get('id')}` in `register/watch-register.yaml`."
            )

    # The test fetch is a single plain GET parsed with the standard HTML parser — no browser, no PDF parser:
    # this job holds a write token, so it does the minimum with third-party bytes.
    reading = "Not tested (PDFs are first read by the daily check)." if doc["format"] == "pdf" else "Not tested."
    if probe and doc["format"] == "html":
        with tempfile.TemporaryDirectory() as tmp:
            # Lint the URL before fetching it: the value comes from a form.
            trial = Path(tmp) / "trial.yaml"
            trial.write_text(
                yaml.safe_dump({"version": 1, "defaults": {"timezone": "UTC"}, "watches": [entry]}), encoding="utf-8"
            )
            url_ok = not lint_report(trial).errors
            if url_ok:
                res = check.probe(paths, doc["url"], doc["format"], doc.get("selector"), Path(tmp))
                if not res["ok"]:
                    reading = f"⚠️ A test fetch failed ({quoted(res['error'])}). The watch is added anyway; if the daily check also fails you will be told."
                elif res["thin"]:
                    doc["fetch"] = "rendered"
                    reading = f"A plain fetch returned almost no text ({res['chars']} characters), so this page is built by JavaScript. Set to **rendered** (headless browser) fetching."
                else:
                    reading = f"✅ Test fetch read {res['chars']:,} characters of text."

    original = paths.register.read_text(encoding="utf-8")
    append_yaml(paths.register, "watches", entry, "")
    report = lint_report(paths.register)
    index = len(load_register(paths.register)["watches"]) - 1
    problems = [str(e) for e in report.watch_errors(index)] + [str(e) for e in report.register_errors()]
    if problems:
        paths.register.write_text(original, encoding="utf-8")
        raise IntakeError(
            "The register check rejected this entry:\n\n" + "\n".join(f"- {p.split(': ', 1)[-1]}" for p in problems)
        )

    warnings = [str(w).split(": ", 1)[-1] for w in report.warnings if w.watch == index]
    rights = entry.get("rights") or {}
    body_md = [
        f"Adds a watch on {quoted(entry['counterparty'])} — {quoted(doc['title'])} (`{entry['id']}`).",
        "",
        f"- Document: {quoted(doc['url'])}",
        f"- Incorporated by: {quoted(entry['incorporated_by'][0]['agreement'])} (we are the {quoted(entry['incorporated_by'][0]['our_side'])})",
        *(
            f"- {name.replace('_', ' ').capitalize()}: {r['window_days']} days from {r['runs_from']}"
            for name, r in rights.items()
        ),
        f"- Page test: {reading}",
        "",
        "**Merge this pull request to start watching.** The first daily check records a baseline; alerts start with the first change after that.",
    ]
    if not rights:
        body_md += [
            "",
            "⚠️ No notice or objection period was given, so alerts for this document will carry no deadline.",
        ]
    if warnings:
        body_md += ["", "Notes from the register check:", *(f"- {quoted(w)}" for w in warnings)]
    body_md += [
        "",
        "_Review the entry against the executed agreement before merging — the deadlines the monitor computes are only as good as what is recorded here._",
    ]
    # The title becomes the commit subject on merge, where "Fixes #N" would also act: the id is a slug.
    return f"Watch {entry['id']}", "\n".join(body_md)


# --- log-notice ---------------------------------------------------------------

NOTICE_HEADER = """\
# Vendor notice log — HUMAN-OWNED. One entry per formal notice of a change that a
# counterparty sent you. Used only for deadline arithmetic: a right whose window
# `runs_from: notice` is dated from the `received` date logged here.
# Add entries with the "Log a vendor notice" issue form, or by hand.

version: 1

notices:
"""


def find_watch(reg: dict[str, Any], wanted: str) -> dict[str, Any]:
    watches = [w for w in reg.get("watches") or [] if isinstance(w, dict) and w.get("status") != "example"]
    key = wanted.strip().lower()
    exact = [w for w in watches if str(w.get("id")).lower() == key]
    if exact:
        return exact[0]
    # Every word of the answer must appear somewhere in the watch's id, vendor, title or type,
    # so "AcmeCloud DPA" finds "AcmeCloud, Inc. — Data Processing Addendum" (id acmecloud-dpa).
    words = re.findall(r"[a-z0-9]+", key)

    def haystack(w: dict[str, Any]) -> str:
        doc = w.get("document") or {}
        return f"{w.get('id', '')} {w.get('counterparty', '')} {doc.get('title', '')} {doc.get('type', '')}".lower()

    hits = [w for w in watches if words and all(word in haystack(w) for word in words)]
    listing = "\n".join(
        f"- `{w.get('id')}` — {w.get('counterparty')}: {(w.get('document') or {}).get('title')}"
        for w in (hits or watches)
    )
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise IntakeError(
            f"No watched document matches “{wanted[:80]}”. Watched documents:\n\n{listing or '- (none yet)'}"
        )
    raise IntakeError(f"“{wanted[:80]}” matches more than one watched document — use the id in backticks:\n\n{listing}")


def log_notice(root: Path, body: str) -> tuple[str, str]:
    paths = check.Paths(root)
    form = parse_form(body)
    for label in ("which document is the notice about?", "date the notice was received", "how did it arrive?"):
        if not form.get(label):
            raise IntakeError(f"**{label.capitalize()}** is required.")
    reg = load_register(paths.register)
    watch = find_watch(reg, form["which document is the notice about?"])
    received = parse_date(form["date the notice was received"], "Date the notice was received")
    # "Today" where the lawyers are, not where the runner is (UTC): a notice received this
    # morning in Sydney is not in the future.
    tz = (reg.get("defaults") or {}).get("timezone") if isinstance(reg.get("defaults"), dict) else None
    today = clocks.local_date(datetime.now(timezone.utc).isoformat(), tz) or date.today()
    if received is None or received > today:
        raise IntakeError("**Date the notice was received** cannot be in the future.")
    channel = code(form["how did it arrive?"])
    if channel not in clocks.NOTICE_CHANNELS:
        raise IntakeError("**How did it arrive?** — choose one of the listed options.")
    entry: dict[str, Any] = {"watch": watch["id"], "received": received, "channel": channel}
    if form.get("what does the notice say? (optional)"):
        entry["summary"] = one_line(form["what does the notice say? (optional)"])
    original = paths.notice_log.read_text(encoding="utf-8") if paths.notice_log.exists() else None
    append_yaml(paths.notice_log, "notices", entry, NOTICE_HEADER)
    _, errors = clocks.load_notices(paths.notice_log)
    if errors:
        if original is None:
            paths.notice_log.unlink()
        else:
            paths.notice_log.write_text(original, encoding="utf-8")
        raise IntakeError("The notice could not be logged:\n\n" + "\n".join(f"- {e}" for e in errors))
    doc = watch.get("document") or {}
    today_noon = date.today().isoformat() + "T12:00:00Z"
    windows: list[str] = []
    for name, r in (watch.get("rights") or {}).items():
        if not isinstance(r, dict) or r.get("runs_from") != "notice" or not isinstance(r.get("window_days"), int):
            continue
        clock = clocks.compute(
            {"id": watch["id"], "rights": {name: r}},
            detected_at=today_noon,
            prior_confirmed_at=None,
            tz=None,
            notices=[entry],
        )[0]
        label = str(name).replace("_", " ")
        due = clock["conservative_deadline"] or "already past the window the monitor looks back over"
        windows.append(f"{label}: {r['window_days']} days → {due}")
    body_md = [
        f"Logs a vendor notice for {quoted(watch.get('counterparty'))} — {quoted(doc.get('title'))} (`{watch['id']}`), received **{received.isoformat()}** via {quoted(channel)}.",
        "",
        *(
            ["Windows that run from notice, counted from that date:", *(f"- {w}" for w in windows)]
            if windows
            else ["No right on this document runs from notice, so this is recorded for the file only."]
        ),
        "",
        "**Merge to record it.** Deadlines in later alerts for this document will use this date. Calendar-day count — check the contract's counting convention.",
    ]
    return f"Log notice: {watch['id']} ({received.isoformat()})", "\n".join(body_md)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("add-watch", "log-notice"):
        s = sub.add_parser(name)
        s.add_argument("--body", required=True, help="file holding the issue body")
        s.add_argument("--out-dir", default=".")
        if name == "add-watch":
            s.add_argument("--no-probe", action="store_true", help="skip the test fetch")
    args = ap.parse_args(argv)
    root, out = Path(args.root).resolve(), Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    body = Path(args.body).read_text(encoding="utf-8")
    try:
        if args.cmd == "add-watch":
            title, text = add_watch(root, body, probe=not args.no_probe)
        else:
            title, text = log_notice(root, body)
    except IntakeError as e:
        (out / "error.md").write_text(
            f"I couldn't process this form:\n\n{e}\n\nEdit the issue to fix it and it will be processed again.\n",
            encoding="utf-8",
        )
        print(f"intake rejected: {e}", file=sys.stderr)
        return 1
    (out / "title.txt").write_text(title + "\n", encoding="utf-8")
    (out / "body.md").write_text(text + "\n", encoding="utf-8")
    print(title)
    return 0


if __name__ == "__main__":
    sys.exit(main())
