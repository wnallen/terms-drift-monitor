#!/usr/bin/env python3
"""Write a fictitious but realistic monitor tree, so the dashboard can be seen working.

    python3 scripts/demo.py DIR            # then: python3 scripts/dashboard.py --root DIR
    python3 scripts/dashboard.py --demo    # the same, in one step

Every vendor, agreement, person and URL here is invented (`.example` hosts).
The tree is built with the monitor's own code — `check.write_diff` for diffs,
`clocks.compute` for deadlines, `check.save_state` for the state file — and all
dates are relative to the day it is generated, so the docket always shows a
live mix: a deadline days away, one that has passed on the conservative
reading, an unclassified change from this morning, a page that cannot be read.

Nothing here is read by the daily check or the reviewing agent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check
import clocks
import yaml

TZ = "America/New_York"
DEMO_REPO = "https://github.com/your-org/terms-drift-monitor"

# --- the documents, as the normalizer would emit them --------------------------

DPA = """# Halcyon Cloud Data Processing Addendum

Last updated: {updated}

This Data Processing Addendum ("DPA") forms part of the agreement between Halcyon Cloud, Inc. ("Halcyon") and the customer identified in the applicable order ("Customer").

## 1. Definitions

"Customer Personal Data" means personal data that Halcyon processes on behalf of Customer in providing the Services.

"Subprocessor" means a third party engaged by Halcyon to process Customer Personal Data.

## 2. Roles and scope

Customer is the controller and Halcyon is the processor of Customer Personal Data. Halcyon will process Customer Personal Data only on Customer's documented instructions, including as set out in the Agreement and this DPA.

## 3. Use of data

{use}

## 4. Security

Halcyon will maintain the technical and organisational measures described in the Security Addendum. Halcyon will not materially decrease the overall security of the Services during the term.

## 5. Personal data breach

Halcyon will notify Customer without undue delay, and in any event within {breach} hours, after becoming aware of a personal data breach affecting Customer Personal Data.

## 6. Subprocessors

Customer authorises Halcyon to engage the Subprocessors listed at halcyon-cloud.example/legal/subprocessors. Halcyon will post any new Subprocessor to that list at least 30 days before it processes Customer Personal Data. Customer may object on reasonable data-protection grounds within that period.

## 7. International transfers

Where Customer Personal Data is transferred outside the EEA or the United Kingdom, the Standard Contractual Clauses apply as set out in Annex 2.

## 8. Audits

Halcyon will make available its most recent SOC 2 Type II report on request, no more than once in any twelve-month period.

## 9. Deletion and return

On termination Halcyon will delete Customer Personal Data within {deletion} days, unless retention is required by law.

## 10. Changes to this DPA

Halcyon may update this DPA from time to time. Halcyon will give Customer at least 30 days' notice by email of any change that materially reduces Customer's rights. Customer may object in writing within 30 days of that notice.

## 11. Contact

Questions about this DPA may be sent to {contact}.
"""
DPA_USE_OLD = (
    "Halcyon will not use Customer Personal Data for any purpose other than providing the Services to Customer."
)
DPA_USE_NEW = (
    "Halcyon will not use Customer Personal Data for any purpose other than providing the Services to Customer, "
    "except that Halcyon may use Customer Personal Data and usage data to develop, train and improve its products "
    "and services, including machine-learning models, unless Customer opts out through the admin console."
)

SUBPROCESSORS = """# Halcyon Cloud Subprocessors

Halcyon Cloud, Inc. engages the following Subprocessors to process Customer Personal Data.

## Infrastructure

- Stratus Hosting LLC — United States — cloud infrastructure
- Nordkap Datacenter AS — Norway — cloud infrastructure (EU region)

## Service providers

- Pinemail Systems, Inc. — United States — transactional email
- Brightdesk Ltd — Ireland — customer support ticketing
{extra}
## Affiliates

- Halcyon Cloud Ireland Ltd — Ireland — support and engineering

We post new Subprocessors here at least 30 days before they begin processing Customer Personal Data.
"""

AI_TERMS = """# Brightline AI Services Terms

Effective date: {updated}

These AI Services Terms apply to Customer's use of Brightline Insight and any other feature identified as an AI Service.

## 1. Inputs and outputs

As between the parties, Customer owns its Inputs and, to the extent permitted by law, the Outputs generated for it.

## 2. Model training

{training}

## 3. Third-party models

Brightline may route Inputs to the third-party model providers listed in the Documentation. {providers}

## 4. Accuracy

Outputs are generated by statistical models and may be inaccurate. Customer is responsible for evaluating Outputs before relying on them.

## 5. Restrictions

Customer will not use the AI Services to make decisions that produce legal or similarly significant effects on individuals without human review.

## 6. Indemnity

Brightline will defend Customer against any third-party claim that an Output, used as permitted, infringes that third party's copyright{indemnity}.

## 7. Changes

Brightline may modify these terms by posting an updated version. Material changes take effect 45 days after Brightline notifies Customer by email.
"""

SLA = """# Tessera Payments Service Level Agreement

Version {version}

## 1. Availability commitment

Tessera will make the Payments API available {uptime}% of the time in each calendar month, excluding Scheduled Maintenance.

## 2. Scheduled maintenance

Tessera will give at least {maint} hours' notice of Scheduled Maintenance through the status page.

## 3. Service credits

If monthly availability falls below the commitment, Merchant may claim a credit against the next invoice:

- Below {uptime}% but at or above 99.0%: {credit_a}% of monthly fees
- Below 99.0% but at or above 95.0%: {credit_b}% of monthly fees
- Below 95.0%: {credit_c}% of monthly fees

Credits must be claimed within {claim} days of the end of the month in which the shortfall occurred.

## 4. Exclusive remedy

Service credits are Merchant's sole and exclusive remedy for any failure to meet the availability commitment.

## 5. Changes

Tessera may change this SLA by posting a revised version. A change that reduces a commitment takes effect 15 days after posting, during which Merchant may terminate the affected service.
"""

AUP = """# Corvid Messaging Acceptable Use Policy

Last revised: {updated}

## 1. Prohibited content

Customer will not send messages that are unlawful, deceptive, or that the recipient has not consented to receive.

## 2. Volume and throughput

Customer will keep message volume within the limits published for its plan.

## 3. Enforcement

Corvid may suspend sending immediately where it reasonably believes this policy has been breached.
"""

SECURITY = """# Lumen CRM Security Addendum

{heading}

## 1. Certifications

Lumen maintains ISO/IEC 27001 certification and undergoes an annual SOC 2 Type II examination.

## 2. Encryption

Customer Data is encrypted in transit using TLS 1.2 or later and at rest using AES-256.

## 3. Access control

Access to production systems requires multi-factor authentication and is limited to personnel with a business need.

## 4. Penetration testing

Lumen commissions an independent penetration test at least annually and remediates critical findings within 30 days.

## 5. Incident response

Lumen will notify Customer of a confirmed security incident affecting Customer Data within 72 hours.
"""

SUPPLIER_CODE = """# Meridian Retail Group Supplier Code of Conduct

Issued {updated}

## 1. Scope

This Code applies to every supplier of goods or services to Meridian Retail Group and to their subcontractors.

## 2. Labour standards

Suppliers will comply with applicable wage and working-time law and will not use forced or child labour.

## 3. Data protection

Suppliers handling Meridian customer data will comply with Meridian's Information Security Requirements.

## 4. Audit

Meridian may audit compliance with this Code on 10 business days' notice.

## 5. Updates

Meridian may update this Code by posting a new version. Continued supply after 60 days constitutes acceptance.
"""

PRIVACY = """# Orrery Data Privacy Policy

Last updated {updated}

## Information we collect

We collect account details, usage information and device identifiers when you use the Orrery platform.

## How we use information

We use information to provide, secure and improve the platform, and to communicate with you about it.

## Sharing

We share information with service providers acting on our behalf and where required by law.
"""


def _d(now: datetime, days: int) -> datetime:
    """08:24Z `days` days before the reference moment; day 0 is the reference moment itself."""
    if days == 0:
        return now
    return (now - timedelta(days=days)).replace(hour=8, minute=24, second=0, microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H%MZ")


def _long(dt: datetime) -> str:
    return f"{dt.day} {dt.strftime('%B %Y')}"


def register(now: datetime) -> dict[str, Any]:
    def day(offset: int) -> str:
        return (now + timedelta(days=offset)).date().isoformat()

    objection = {
        "required": True,
        "method": "posting_only",
        "clause": "DPA §6",
        "window_days": 30,
        "runs_from": "posting",
        "remedy": (
            "Written objection on reasonable data-protection grounds; failing resolution, terminate the affected "
            "service without penalty."
        ),
    }
    halcyon_msa = {
        "agreement": "Halcyon Master Subscription Agreement",
        "executed": day(-520),
        "our_side": "customer",
        "incorporation_clause": 'MSA §12.3 — DPA incorporated by reference "as updated from time to time"',
        "renewal_date": day(210),
        "owner": "priya.raman@ourco.example",
    }
    return {
        "version": 1,
        "defaults": {"timezone": TZ},
        "watches": [
            {
                "id": "halcyon-dpa",
                "status": "active",
                "counterparty": "Halcyon Cloud, Inc.",
                "document": {
                    "title": "Halcyon Cloud Data Processing Addendum",
                    "type": "dpa",
                    "url": "https://www.halcyon-cloud.example/legal/dpa",
                    "format": "html",
                    "selector": "main",
                    "change_log_url": "https://www.halcyon-cloud.example/legal/changelog",
                },
                "incorporated_by": [
                    halcyon_msa,
                    {
                        "agreement": "Halcyon Analytics Order Form No. 3",
                        "executed": day(-140),
                        "our_side": "customer",
                        "incorporation_clause": "Order Form §4 — incorporates the MSA and the DPA",
                        "renewal_date": day(225),
                        "owner": "daniel.okafor@ourco.example",
                    },
                ],
                "rights": {
                    "amendment_notice": {
                        "required": True,
                        "method": "email",
                        "clause": "DPA §10",
                        "window_days": 30,
                        "runs_from": "notice",
                        "remedy": (
                            "Written objection within 30 days of notice; if unresolved, terminate the affected "
                            "Services and receive a pro-rata refund of prepaid fees."
                        ),
                    },
                    "subprocessor_objection": objection,
                },
                "notes": "Halcyon tends to batch DPA edits with subprocessor additions — check both when either moves.",
            },
            {
                "id": "halcyon-subprocessors",
                "status": "active",
                "counterparty": "Halcyon Cloud, Inc.",
                "document": {
                    "title": "Halcyon Cloud Subprocessors",
                    "type": "subprocessor_list",
                    "url": "https://www.halcyon-cloud.example/legal/subprocessors",
                    "format": "html",
                    "fetch": "rendered",
                    "selector": "#subprocessor-list",
                },
                "incorporated_by": [{**halcyon_msa, "incorporation_clause": "DPA §6 (list incorporated by reference)"}],
                "rights": {"subprocessor_objection": objection},
                "notes": None,
            },
            {
                "id": "brightline-ai-terms",
                "status": "active",
                "counterparty": "Brightline Analytics Ltd",
                "document": {
                    "title": "Brightline AI Services Terms",
                    "type": "ai_terms",
                    "url": "https://brightline-analytics.example/terms/ai",
                    "format": "html",
                },
                "incorporated_by": [
                    {
                        "agreement": "Brightline Enterprise Agreement",
                        "executed": day(-313),
                        "our_side": "customer",
                        "incorporation_clause": "EA §2.4 — Service-Specific Terms apply as posted and updated",
                        "renewal_date": day(52),
                        "owner": "priya.raman@ourco.example",
                    }
                ],
                "rights": {
                    "amendment_notice": {
                        "required": True,
                        "method": "email",
                        "clause": "AI Terms §7",
                        "window_days": 45,
                        "runs_from": "notice",
                        "remedy": (
                            "Material changes take effect 45 days after email notice; Customer may terminate the AI "
                            "Services before the effective date."
                        ),
                    }
                },
                "notes": "Product team uses Brightline Insight on customer support transcripts.",
            },
            {
                "id": "tessera-sla",
                "status": "active",
                "counterparty": "Tessera Payments B.V.",
                "document": {
                    "title": "Tessera Payments Service Level Agreement",
                    "type": "sla",
                    "url": "https://docs.tessera-payments.example/legal/sla.pdf",
                    "format": "pdf",
                },
                "incorporated_by": [
                    {
                        "agreement": "Tessera Merchant Services Agreement",
                        "executed": day(-410),
                        "our_side": "customer",
                        "incorporation_clause": "MSA Schedule 2 — SLA as published at the SLA URL",
                        "renewal_date": day(320),
                        "owner": "marta.lindqvist@ourco.example",
                    }
                ],
                "rights": {
                    "amendment_notice": {
                        "required": False,
                        "method": "posting_only",
                        "clause": "SLA §5",
                        "window_days": 15,
                        "runs_from": "posting",
                        "remedy": "Terminate the affected service within 15 days of posting of a reduced commitment.",
                    }
                },
                "notes": None,
            },
            {
                "id": "corvid-aup",
                "status": "active",
                "counterparty": "Corvid Messaging, Inc.",
                "document": {
                    "title": "Corvid Messaging Acceptable Use Policy",
                    "type": "aup",
                    "url": "https://corvid-messaging.example/legal/acceptable-use",
                    "format": "html",
                },
                "incorporated_by": [
                    {
                        "agreement": "Corvid Platform Agreement",
                        "executed": day(-95),
                        "our_side": "customer",
                        "incorporation_clause": "Platform Agreement §3.1",
                        "renewal_date": day(270),
                        "owner": "daniel.okafor@ourco.example",
                    }
                ],
                "rights": {
                    "amendment_notice": {
                        "required": True,
                        "method": "portal",
                        "clause": "Platform Agreement §14.2",
                        "window_days": 30,
                        "runs_from": "notice",
                        "remedy": "Terminate for convenience within 30 days of notice of a materially adverse change.",
                    }
                },
                "notes": None,
            },
            {
                "id": "lumen-security",
                "status": "active",
                "counterparty": "Lumen CRM GmbH",
                "document": {
                    "title": "Lumen CRM Security Addendum",
                    "type": "security_addendum",
                    "url": "https://trust.lumen-crm.example/security-addendum",
                    "format": "html",
                    "fetch": "rendered",
                },
                "incorporated_by": [
                    {
                        "agreement": "Lumen CRM Subscription Agreement",
                        "executed": day(-327),
                        "our_side": "customer",
                        "incorporation_clause": "Subscription Agreement §8 — Security Addendum, which Lumen may update "
                        "provided it does not materially reduce protection",
                        "renewal_date": day(38),
                        "owner": "marta.lindqvist@ourco.example",
                    }
                ],
                "rights": {
                    "amendment_notice": {
                        "required": True,
                        "method": "email",
                        "clause": "Subscription Agreement §8.3",
                        "window_days": 30,
                        "runs_from": "notice",
                        "remedy": "Object in writing; Lumen must restore the prior commitment or permit termination.",
                    }
                },
                "notes": None,
            },
            {
                "id": "meridian-supplier-code",
                "status": "active",
                "counterparty": "Meridian Retail Group plc",
                "document": {
                    "title": "Meridian Retail Group Supplier Code of Conduct",
                    "type": "other",
                    "url": "https://suppliers.meridian-retail.example/code-of-conduct",
                    "format": "html",
                },
                "incorporated_by": [
                    {
                        "agreement": "Meridian Master Supply Agreement",
                        "executed": day(-30),
                        "our_side": "vendor",
                        "incorporation_clause": "MSA §6.2 — Supplier shall comply with the Code as amended",
                        "renewal_date": None,
                        "owner": None,
                    }
                ],
                "rights": {
                    "amendment_notice": {
                        "required": False,
                        "method": "posting_only",
                        "clause": "Code §5",
                        "window_days": 60,
                        "runs_from": "posting",
                        "remedy": "Continued supply after 60 days constitutes acceptance; raise objections before then.",
                    }
                },
                "notes": "We are the supplier here: a new obligation in the Code binds us.",
            },
            {
                "id": "orrery-privacy",
                "status": "paused",
                "counterparty": "Orrery Data Ltd",
                "document": {
                    "title": "Orrery Data Privacy Policy",
                    "type": "privacy_policy",
                    "url": "https://orrery-data.example/privacy",
                    "format": "html",
                },
                "incorporated_by": [],
                "rights": {},
                "notes": "Paused while procurement decides whether to renew the pilot.",
            },
        ],
    }


def versions(now: datetime) -> dict[str, list[tuple[int, str]]]:
    """Per watch: (days ago it was snapshotted, normalized text), oldest first."""

    def upd(days: int) -> str:
        return _long(_d(now, days))

    dpa = {"contact": "privacy@halcyon-cloud.example", "use": DPA_USE_OLD, "breach": "48", "deletion": "30"}
    sla = {
        "version": "3.1",
        "uptime": "99.95",
        "maint": "72",
        "credit_a": "10",
        "credit_b": "25",
        "credit_c": "50",
        "claim": "60",
    }
    ai = {
        "training": "Brightline does not use Inputs or Outputs to train models.",
        "providers": "Those providers are contractually prohibited from retaining Inputs.",
        "indemnity": "",
    }
    quill = "- Quillfeather AI, Inc. — United States — model inference for Halcyon Assist\n"
    lexa = "- Lexaphone GmbH — Germany — call transcription\n"
    return {
        "halcyon-dpa": [
            (212, DPA.format(updated=upd(240), **dpa)),
            (96, DPA.format(updated=upd(97), **{**dpa, "contact": "dpo@halcyon-cloud.example"})),
            (
                9,
                DPA.format(
                    updated=upd(10),
                    **{
                        **dpa,
                        "contact": "dpo@halcyon-cloud.example",
                        "use": DPA_USE_NEW,
                        "breach": "72",
                        "deletion": "90",
                    },
                ),
            ),
        ],
        "halcyon-subprocessors": [
            (212, SUBPROCESSORS.format(extra="")),
            (118, SUBPROCESSORS.format(extra=lexa)),
            (0, SUBPROCESSORS.format(extra=lexa + quill)),
        ],
        "brightline-ai-terms": [
            (150, AI_TERMS.format(updated=upd(170), **ai)),
            (
                3,
                AI_TERMS.format(
                    updated=upd(4),
                    training=(
                        "Brightline does not use Inputs or Outputs to train generally available models. Brightline may "
                        "use de-identified Inputs and Outputs to evaluate and fine-tune models that serve Customer's "
                        "account."
                    ),
                    providers="Those providers may retain Inputs for up to 30 days for abuse monitoring.",
                    indemnity=", up to the fees paid in the preceding twelve months",
                ),
            ),
        ],
        "tessera-sla": [
            (300, SLA.format(**sla)),
            (
                14,
                SLA.format(
                    **{**sla, "version": "3.2", "uptime": "99.9", "maint": "48", "credit_a": "5", "claim": "30"}
                ),
            ),
        ],
        "corvid-aup": [(95, AUP.format(updated=upd(130)))],
        "lumen-security": [
            (180, SECURITY.format(heading="Version 4, published " + upd(200))),
            (61, SECURITY.format(heading="Version 4 — published " + upd(200) + " — Lumen CRM GmbH, Berlin")),
        ],
        "meridian-supplier-code": [(30, SUPPLIER_CODE.format(updated=upd(75)))],
        "orrery-privacy": [(160, PRIVACY.format(updated=upd(190)))],
    }


def _analysis(title: str, severity: str, cats: str, what: list[str], exposure: list[str], clock_rows: list[str]) -> str:
    return "\n".join(
        [
            f"# {title}",
            "",
            f"**Severity:** `{severity}` · **Categories:** {cats}",
            "",
            "_Draft for attorney review — not legal advice._",
            "",
            "## What changed",
            "",
            *what,
            "",
            "## Exposure",
            "",
            "| Agreement | Side | Clause | Owner | Renewal |",
            "|---|---|---|---|---|",
            *exposure,
            "",
            "## Clocks",
            "",
            "| Right | Trigger basis | Conservative deadline | Latest plausible | Remedy |",
            "|---|---|---|---|---|",
            *clock_rows,
            "",
            "Counting is trigger date + window in calendar days — check the contract's counting convention.",
            "",
            "## Recommended next steps",
            "",
            "1. Review the [diff](diff.md) against the executed agreement(s).",
            "2. Confirm the trigger date on the contractual notice channel.",
            "3. Calendar the conservative deadline now.",
            "4. If objecting, draft the objection referencing the clause above and send it before the deadline.",
            "5. Notify the agreement owner; note any renewal leverage.",
            "6. If accepting, record the decision and close the issue.",
            "",
        ]
    )


def build(root: Path, now: datetime | None = None) -> Path:
    """Write the demo tree under `root` and return it."""
    now = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0) - timedelta(hours=2)
    root.mkdir(parents=True, exist_ok=True)
    paths = check.Paths(root)
    reg = register(now)
    (root / "register").mkdir(exist_ok=True)
    paths.register.write_text(yaml.safe_dump(reg, sort_keys=False, allow_unicode=True, width=100), encoding="utf-8")
    notice_day = (now - timedelta(days=24)).date()
    paths.notice_log.write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "notices": [
                    {
                        "watch": "halcyon-dpa",
                        "received": notice_day,
                        "channel": "email",
                        "summary": "Email to legal-notices@: DPA updated, product-improvement language and breach timing",
                        "logged_by": "priya.raman@ourco.example",
                        "source": "legal-notices mailbox",
                    }
                ],
            },
            sort_keys=False,
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    by_id = {w["id"]: w for w in reg["watches"]}
    notices, _ = clocks.load_notices(paths.notice_log, set(by_id))

    state: dict[str, Any] = {}
    snaps: dict[str, list[dict[str, Any]]] = {}
    for wid, docs in versions(now).items():
        watch = by_id[wid]
        doc = watch["document"]
        entry = check.state_entry(state, wid)
        snaps[wid] = []
        for days, text in docs:
            when = _d(now, days)
            sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            rel = f"snapshots/{wid}/{_ts(when)}.md"
            pipeline = "browser" if doc.get("fetch") == "rendered" else "curl"
            meta = {
                "url": doc["url"],
                "effective_url": doc["url"],
                "fetched_at": _iso(when),
                "sha256": sha,
                "source_format": doc.get("format", "html"),
                "charset": "utf-8",
                "selector": doc.get("selector"),
                "normalizer_version": "3",
                "extractor": "pypdf 7.3.1" if doc.get("format") == "pdf" else None,
                "pipeline": pipeline,
                "renderer": "chromium 141.0" if pipeline == "browser" else None,
                "page_last_updated": check.page_last_updated(text),
                "notes": None,
            }
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
            (root / rel.replace(".md", ".meta.json")).write_text(
                json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
            if snaps[wid]:
                prev = snaps[wid][-1]
                check.write_diff(
                    root / "alerts" / wid / _ts(when) / "diff.md", wid, _ts(when), prev["rel"], rel, prev["text"], text
                )
            snaps[wid].append({"ts": _ts(when), "rel": rel, "text": text, "sha": sha, "when": when})
        last = snaps[wid][-1]
        entry.update(
            last_checked=_iso(now),
            last_hash=last["sha"],
            last_snapshot=last["rel"],
            hash_confirmed_at=_iso(now),
            consecutive_failures=0,
        )
    state["orrery-privacy"].update(last_checked=_iso(_d(now, 41)), hash_confirmed_at=_iso(_d(now, 41)))
    state["corvid-aup"].update(consecutive_failures=5, hash_confirmed_at=_iso(_d(now, 5)))

    def alert(wid: str, idx: int, severity: str, issue: int, deadline: str | None, closed: int | None = None) -> None:
        s, prev = snaps[wid][idx], snaps[wid][idx - 1]
        item = {
            "id": f"{wid}/{s['ts']}",
            "from_hash": prev["sha"],
            "to_hash": s["sha"],
            "severity": severity,
            "issue_url": f"{DEMO_REPO}/issues/{issue}",
            "conservative_deadline": deadline,
            "raised_at": _iso(s["when"] + timedelta(minutes=19)),
        }
        if closed is None:
            state[wid]["open_alerts"].append(item)
        else:
            state[wid]["closed_alerts"].append({**item, "closed_at": _iso(_d(now, closed))})

    def table(wid: str, idx: int, prior_days: int) -> list[dict[str, Any]]:
        s = snaps[wid][idx]
        return clocks.compute(
            by_id[wid],
            detected_at=_iso(s["when"]),
            prior_confirmed_at=_iso(_d(now, prior_days)),
            tz=TZ,
            notices=notices,
            as_of=clocks.local_date(_iso(now), TZ),
        )

    def rows(cl: list[dict[str, Any]], only: str) -> list[str]:
        return [
            f"| {c['right'].replace('_', ' ')} ({c['clause']}) | {c['basis']} | **{c['conservative_deadline']}** | "
            f"{c['latest_deadline']} | {c['remedy']} |"
            for c in cl
            if c["right"] == only
        ]

    def exposure(wid: str) -> list[str]:
        return [
            f"| {i['agreement']} | {i['our_side']} | {i['incorporation_clause']} | {i.get('owner') or '—'} | "
            f"{i.get('renewal_date') or '—'} |"
            for i in by_id[wid]["incorporated_by"]
        ]

    def deadline(cl: list[dict[str, Any]], only: str) -> str | None:
        return next((c["conservative_deadline"] for c in cl if c["right"] == only), None)

    # 1. Material DPA change, notice logged 24 days ago: six days left.
    cl = table("halcyon-dpa", 2, 10)
    alert("halcyon-dpa", 2, "material", 41, deadline(cl, "amendment_notice"))
    (root / "alerts" / "halcyon-dpa" / snaps["halcyon-dpa"][2]["ts"] / "analysis.md").write_text(
        _analysis(
            "Halcyon Cloud, Inc. — Data Processing Addendum changed",
            "material",
            "`data_use_ai_training`, `security_commitments`, `retention_deletion`",
            [
                "Three changes to the DPA, all adverse to the customer:",
                "",
                "- **§3 Use of data** — a new carve-out permits use of Customer Personal Data to train "
                "machine-learning models, on an opt-out basis.",
                "  - Before: “…for any purpose other than providing the Services to Customer.”",
                "  - After: “…except that Halcyon may use Customer Personal Data and usage data to develop, train "
                "and improve its products and services, including machine-learning models, unless Customer opts out "
                "through the admin console.”",
                "- **§5 Personal data breach** — notification period extended from `48` to `72` hours.",
                "- **§9 Deletion and return** — deletion period extended from `30` to `90` days after termination.",
                "",
                "The subprocessor objection right (DPA §6) is not engaged: no subprocessor was added by this change.",
            ],
            exposure("halcyon-dpa"),
            rows(cl, "amendment_notice"),
        ),
        encoding="utf-8",
    )
    # 2. Subprocessor added four months ago: reviewed and closed.
    alert(
        "halcyon-subprocessors",
        1,
        "material",
        27,
        (snaps["halcyon-subprocessors"][1]["when"] + timedelta(days=29)).date().isoformat(),
        closed=101,
    )
    # 3. AI terms: material, runs from notice, none logged.
    cl = table("brightline-ai-terms", 1, 4)
    alert("brightline-ai-terms", 1, "material", 44, deadline(cl, "amendment_notice"))
    (root / "alerts" / "brightline-ai-terms" / snaps["brightline-ai-terms"][1]["ts"] / "analysis.md").write_text(
        _analysis(
            "Brightline Analytics Ltd — AI Services Terms changed",
            "material",
            "`data_use_ai_training`, `liability_indemnity`",
            [
                "- **§2 Model training** — the flat prohibition on training is narrowed to “generally available "
                "models”; de-identified Inputs and Outputs may now be used to fine-tune account-level models.",
                "- **§3 Third-party models** — providers may now retain Inputs for up to 30 days.",
                "- **§6 Indemnity** — the copyright indemnity is now capped at twelve months' fees.",
                "",
                "No vendor notice is logged. The 45-day window runs from **notice**: detection by the monitor is not "
                "notice. Check the contractual mailbox and log what you find.",
            ],
            exposure("brightline-ai-terms"),
            rows(cl, "amendment_notice"),
        ),
        encoding="utf-8",
    )
    # 4. SLA: found after a three-day gap in checks, so the two readings straddle today.
    cl = table("tessera-sla", 1, 17)
    alert("tessera-sla", 1, "substantive", 38, deadline(cl, "amendment_notice"))
    (root / "alerts" / "tessera-sla" / snaps["tessera-sla"][1]["ts"] / "analysis.md").write_text(
        _analysis(
            "Tessera Payments B.V. — Service Level Agreement changed",
            "substantive",
            "`sla_terms`",
            [
                "- **§1** availability commitment reduced from `99.95%` to `99.9%`.",
                "- **§2** maintenance notice reduced from `72` to `48` hours.",
                "- **§3** first-tier credit reduced from `10%` to `5%`; claim period cut from `60` to `30` days.",
                "",
                "The document could not be read for three days before detection, so the posting date is uncertain: "
                "on the conservative reading the 15-day termination window has **already closed**.",
            ],
            exposure("tessera-sla"),
            rows(cl, "amendment_notice"),
        ),
        encoding="utf-8",
    )
    # 5. A page that stopped being readable five days ago.
    state["corvid-aup"]["open_alerts"].append(
        {
            "id": f"corvid-aup/{_ts(_d(now, 2))}",
            "from_hash": None,
            "to_hash": None,
            "severity": "administrative",
            "issue_url": f"{DEMO_REPO}/issues/43",
            "conservative_deadline": None,
            "raised_at": _iso(_d(now, 2) + timedelta(minutes=11)),
        }
    )
    # 6. This morning's change, not yet reviewed.
    sub = snaps["halcyon-subprocessors"]
    pending = {
        "version": check.PENDING_VERSION,
        "run_ts": sub[2]["ts"],
        "created_at": _iso(now),
        "repo": DEMO_REPO.split("github.com/")[1],
        "notice_log_errors": [],
        "watches": [
            {
                "id": "halcyon-subprocessors",
                "counterparty": "Halcyon Cloud, Inc.",
                "title": "Halcyon Cloud Subprocessors",
                "document_type": "subprocessor_list",
                "url": by_id["halcyon-subprocessors"]["document"]["url"],
                "pipeline": "browser",
                "notes": [],
                "handoff_reason": "change",
                "status": "changed",
                "sha256": sub[2]["sha"],
                "from_hash": sub[1]["sha"],
                "to_hash": sub[2]["sha"],
                "previous_snapshot": sub[1]["rel"],
                "snapshot": sub[2]["rel"],
                "meta": sub[2]["rel"].replace(".md", ".meta.json"),
                "already_alerted": False,
                "detected_at": _iso(now),
                "prior_confirmed_at": _iso(_d(now, 1)),
                "diff_path": f"alerts/halcyon-subprocessors/{sub[2]['ts']}/diff.md",
                "clocks": table("halcyon-subprocessors", 2, 1),
            }
        ],
    }
    paths.pending.mkdir(parents=True, exist_ok=True)
    (paths.pending / f"{sub[2]['ts']}.json").write_text(
        json.dumps(pending, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    check.save_state(paths.state, state)

    report_ts = _ts(_d(now, 3) + timedelta(minutes=20))
    (root / "runs" / f"{report_ts}.md").write_text(
        "\n".join(
            [
                f"# Review {report_ts}",
                "",
                "- Items reviewed: 1",
                "- Alerts raised: 1 — Brightline Analytics Ltd, AI Services Terms (`material`), issue #44",
                "- Alerts deduplicated: 0",
                "- Administrative / cosmetic: none",
                "- Notice log: no entry for `brightline-ai-terms`; the 45-day window runs from notice — flagged.",
                f"- Handoffs resolved: `{snaps['brightline-ai-terms'][1]['ts']}`",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return root


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", help="directory to write the demo tree into (created if missing)")
    args = ap.parse_args(argv)
    out = build(Path(args.dir).resolve())
    print(f"demo tree written to {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
