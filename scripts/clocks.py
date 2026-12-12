#!/usr/bin/env python3
"""Deterministic first-pass deadline arithmetic for a detected change.

Dates are arithmetic, so they are done in code, not by the model. For every
right recorded on a watch this computes a conservative (earliest) deadline and
a latest-plausible one, and states the basis in words.

Inputs are the register (human-owned), the notice log (human-owned) and the
monitor's own timestamps — never text from a fetched page. The page's own
"effective date" is evidence only the reviewing agent/attorney may weigh, and
then only to move a deadline EARLIER.

Counting convention: deadline = trigger date + window_days calendar days. The
contract may count differently (business days, day-after-receipt); every alert
says so.

Everything here is a draft for attorney review.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

NOTICE_LOG_VERSION = 1
NOTICE_KEYS = {"watch", "received", "channel", "summary", "logged_by", "source"}
NOTICE_CHANNELS = {"email", "portal", "post", "in_product", "other"}
# A logged notice is matched to a detected change when it was received within
# this many days before detection (vendors often give advance notice), or at any
# time between detection and the day the clocks are computed (the notice that
# follows the posting, logged after the heads-up).
NOTICE_LOOKBACK_DAYS = 120
COUNTING_CAVEAT = "trigger date + window in calendar days — check the contract's counting convention"


def _zone(tz: str | None) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(str(tz)) if tz else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def local_date(stamp: str | None, tz: str | None) -> date | None:
    """Calendar date, in the register's timezone, of one of the monitor's own UTC timestamps."""
    if not stamp:
        return None
    try:
        dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_zone(tz)).date()


def _as_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def load_notices(path: Path, known_ids: set[str] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """(valid notice entries, error strings) from register/notice-log.yaml. A missing file is empty."""
    if not path.exists():
        return [], []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, OSError, ValueError) as e:
        return [], [f"cannot parse {path.name}: {str(e).splitlines()[0]}"]
    if not isinstance(data, dict):
        return [], [f"{path.name}: top level must be a mapping"]
    errors: list[str] = []
    if data.get("version") != NOTICE_LOG_VERSION:
        errors.append(f"{path.name}: version must be {NOTICE_LOG_VERSION}")
    raw = data.get("notices") or []
    if not isinstance(raw, list):
        return [], [*errors, f"{path.name}: notices must be a list"]
    out: list[dict[str, Any]] = []
    for i, n in enumerate(raw):
        label = f"notices[{i}]"
        if not isinstance(n, dict):
            errors.append(f"{label}: must be a mapping")
            continue
        problems: list[str] = []
        extra = sorted(set(n) - NOTICE_KEYS)
        if extra:
            problems.append(f"unknown key(s) {extra}")
        if not isinstance(n.get("watch"), str) or not n.get("watch"):
            problems.append("watch (a watch id) required")
        elif known_ids is not None and n["watch"] not in known_ids:
            problems.append(f"watch {n['watch']!r} is not in the register")
        received = _as_date(n.get("received"))
        if received is None:
            problems.append("received must be a YYYY-MM-DD date")
        if n.get("channel") not in NOTICE_CHANNELS:
            problems.append(f"channel must be one of {sorted(NOTICE_CHANNELS)}")
        if problems:
            errors.extend(f"{label}: {p}" for p in problems)
            continue
        out.append({**n, "received": received})
    return out, errors


def compute(
    watch: dict[str, Any],
    *,
    detected_at: str,
    prior_confirmed_at: str | None,
    tz: str | None,
    notices: list[dict[str, Any]] | None = None,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    """One clock per right recorded on the watch.

    `prior_confirmed_at` is the last time the monitor saw the PREVIOUS text
    unchanged: the change was posted after that moment, so that date is the
    earliest plausible posting date. `detected_at` is the latest.

    `as_of` is the day the table is being computed, when that is later than
    detection (the review session): notices received up to that day are used,
    and `days_to_conservative` counts from it.
    """
    detected = local_date(detected_at, tz)
    if detected is None:
        return []
    today = max(detected, as_of) if as_of else detected
    earliest = local_date(prior_confirmed_at, tz)
    rights = watch.get("rights") or {}
    if not isinstance(rights, dict):
        return []
    logged = sorted(
        (
            n
            for n in (notices or [])
            if n.get("watch") == watch.get("id")
            and isinstance(n.get("received"), date)
            and detected - timedelta(days=NOTICE_LOOKBACK_DAYS) <= n["received"] <= today
        ),
        key=lambda n: n["received"],
    )
    clocks: list[dict[str, Any]] = []
    for name, r in rights.items():
        if not isinstance(r, dict) or not isinstance(r.get("window_days"), int):
            continue
        window = timedelta(days=int(r["window_days"]))
        runs_from = r.get("runs_from")
        caveats = [COUNTING_CAVEAT]
        notice = logged[-1] if logged else None
        if runs_from == "notice" and notice is not None:
            trigger: date | None = notice["received"]
            conservative: date | None = notice["received"] + window
            latest: date | None = conservative
            basis = f"notice logged as received {notice['received'].isoformat()} via {notice.get('channel')}"
            caveats.append("confirm the logged notice is the notice of THIS change")
            if len(logged) > 1:
                caveats.append(f"{len(logged)} notices logged in the lookback window — the most recent was used")
        else:
            trigger = earliest
            conservative = earliest + window if earliest else None
            latest = detected + window
            if earliest:
                basis = (
                    f"change appeared between {earliest.isoformat()} (last check that still saw the previous text) "
                    f"and {detected.isoformat()} (detection)"
                )
            else:
                basis = f"no earlier check on record — only the detection date {detected.isoformat()} is known"
                caveats.append("conservative deadline unknown: establish when the change was posted")
            if runs_from == "notice":
                caveats.append(
                    f"window runs from NOTICE and none is logged: confirm whether notice was received via "
                    f"{r.get('method') or 'the contractual channel'}. Detection by this monitor is not notice; if none "
                    "was given the window may not have started (and the missing notice is itself worth raising)"
                )
            else:
                caveats.append("window runs from POSTING: the page's own effective date may move this EARLIER")
        clocks.append(
            {
                "right": str(name),
                "clause": r.get("clause"),
                "runs_from": runs_from,
                "method": r.get("method"),
                "window_days": int(r["window_days"]),
                "earliest_trigger": trigger.isoformat() if trigger else None,
                "conservative_deadline": conservative.isoformat() if conservative else None,
                "latest_deadline": latest.isoformat() if latest else None,
                "days_to_conservative": (conservative - today).days if conservative else None,
                "as_of": today.isoformat(),
                "basis": basis,
                "caveats": caveats,
                "remedy": r.get("remedy"),
            }
        )
    return clocks
