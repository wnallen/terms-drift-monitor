"""The Docket page: what it collects, what it refuses to let page text do, and the calendar feed."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import clocks  # noqa: E402
import dashboard  # noqa: E402
import demo  # noqa: E402

HOSTILE = "</script><script>alert(1)</script><img src=x onerror=alert(2)> <!--   &amp;"


class DemoTree(unittest.TestCase):
    tmp: tempfile.TemporaryDirectory[str]
    root: Path
    data: dict

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = demo.build(Path(cls.tmp.name) / "demo")
        cls.data = dashboard.collect(cls.root, repo_url=demo.DEMO_REPO, demo=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def watch(self, wid: str) -> dict:
        return next(w for w in self.data["watches"] if w["id"] == wid)

    def test_demo_register_passes_the_real_lint(self) -> None:
        self.assertEqual(self.data["lint"]["errors"], [])

    def test_open_alerts_and_pending_are_collected(self) -> None:
        open_alerts = [a for w in self.data["watches"] for a in w["alerts"] if a["open"]]
        self.assertEqual(len(open_alerts), 4)
        self.assertEqual(sum(a["health"] for a in open_alerts), 1)
        pending = [p for w in self.data["watches"] for p in w["pending"]]
        self.assertEqual([p["reason"] for p in pending], ["change"])

    def test_notice_dated_deadline_matches_clocks(self) -> None:
        w = self.watch("halcyon-dpa")
        today = clocks.local_date(self.data["generated_at"], self.data["tz"])
        assert today is not None
        alert = next(a for a in w["alerts"] if a["open"])
        notice = date.fromisoformat(w["notices"][0]["received"])
        self.assertEqual(alert["deadline"], (notice + timedelta(days=30)).isoformat())
        version = next(v for v in w["versions"] if v["alert"] == alert["id"])
        self.assertTrue(version["analysis"].startswith("# Halcyon"))
        clock = next(c for c in version["clocks"] if c["right"] == "amendment_notice")
        self.assertEqual(clock["conservative_deadline"], alert["deadline"])

    def test_versions_carry_change_size_and_sections(self) -> None:
        versions = self.watch("halcyon-dpa")["versions"]
        self.assertEqual([v["kind"] for v in versions], ["baseline", "changed", "changed"])
        self.assertIsNone(versions[0]["change"])
        self.assertGreater(versions[2]["change"]["added"], versions[2]["change"]["removed"])
        self.assertIn("3. Use of data", versions[2]["change"]["sections"])
        self.assertEqual(
            self.data["texts"][versions[2]["text"]].splitlines()[0], "# Halcyon Cloud Data Processing Addendum"
        )

    def test_a_queued_change_already_alerted_is_not_listed_twice(self) -> None:
        state_path = self.root / "register" / "watch-state.json"
        original = state_path.read_text(encoding="utf-8")
        try:
            state = json.loads(original)
            pending = json.loads(next((self.root / "runs" / "pending").glob("*.json")).read_text(encoding="utf-8"))
            item = pending["watches"][0]
            state[item["id"]]["open_alerts"].append(
                {"id": f"{item['id']}/{pending['run_ts']}", "from_hash": item["from_hash"], "to_hash": item["to_hash"]}
            )
            state_path.write_text(json.dumps(state), encoding="utf-8")
            again = dashboard.collect(self.root)
            self.assertEqual([p for w in again["watches"] for p in w["pending"]], [])
        finally:
            state_path.write_text(original, encoding="utf-8")

    def test_hygiene_flags_an_unmapped_watch(self) -> None:
        notes = " ".join(h["msg"] for h in self.watch("orrery-privacy")["hygiene"])
        self.assertIn("exposure is unknown", notes)
        self.assertIn("no deadline can be computed", notes)
        self.assertEqual([h for h in self.watch("halcyon-dpa")["hygiene"] if h["level"] == "warn"], [])

    def test_page_is_self_contained_and_locked_down(self) -> None:
        page = dashboard.render(self.data)
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn("default-src 'none'", page)
        self.assertNotRegex(page, r'(?:src|href)="https?://')  # nothing loads from the network
        self.assertEqual(len(re.findall(r"<script\b", page)), 2)
        payload = re.search(r'<script type="application/json" id="docket-data">(.*?)</script>', page, re.S)
        assert payload is not None
        self.assertEqual(json.loads(payload.group(1))["watches"][0]["id"], self.data["watches"][0]["id"])

    def test_fragment_has_no_document_skeleton(self) -> None:
        page = dashboard.render({**self.data, "embed": True})
        self.assertTrue(page.startswith("<title>"))
        self.assertNotIn("<html", page)
        self.assertNotIn("Content-Security-Policy", page)

    def test_calendar_feed_is_well_formed(self) -> None:
        ics = dashboard.build_ics(self.data)
        self.assertTrue(ics.endswith("END:VCALENDAR\r\n"))
        lines = ics.split("\r\n")
        self.assertTrue(all(len(line.encode("utf-8")) <= 75 for line in lines))
        self.assertNotIn("\n", ics.replace("\r\n", ""))
        self.assertEqual(ics.count("BEGIN:VEVENT"), ics.count("END:VEVENT"))
        unfolded = ics.replace("\r\n ", "")
        self.assertIn("SUMMARY:ACT BY (conservative): Halcyon Cloud\\, Inc.", unfolded)
        self.assertIn("SUMMARY:ACT BY (unclassified change): Halcyon Cloud\\, Inc.", unfolded)
        self.assertIn("SUMMARY:Renewal: Lumen CRM Subscription Agreement", unfolded)
        uids = re.findall(r"^UID:(.+)$", unfolded, re.M)
        self.assertEqual(len(uids), len(set(uids)))
        self.assertEqual(uids, re.findall(r"^UID:(.+)$", dashboard.build_ics(self.data).replace("\r\n ", ""), re.M))


class HostileText(unittest.TestCase):
    def test_page_text_cannot_close_the_data_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = demo.build(Path(tmp) / "demo")
            snap = sorted((root / "snapshots" / "halcyon-dpa").glob("*.md"))[-1]
            snap.write_text(snap.read_text(encoding="utf-8") + "\n" + HOSTILE + "\n", encoding="utf-8")
            analysis = next((root / "alerts" / "halcyon-dpa").glob("*/analysis.md"))
            analysis.write_text(analysis.read_text(encoding="utf-8") + "\n" + HOSTILE + "\n", encoding="utf-8")
            data = dashboard.collect(root, demo=True)
            page = dashboard.render(data)
        self.assertTrue(any(HOSTILE in t for t in data["texts"]))  # kept, as data
        self.assertEqual(len(re.findall(r"<script\b", page)), 2)
        self.assertEqual(page.count("</script>"), 2)
        self.assertNotIn("onerror=alert(2)>", page)
        self.assertNotIn(" ", page)
        payload = re.search(r'id="docket-data">(.*?)</script>', page, re.S)
        assert payload is not None
        self.assertTrue(any(HOSTILE in t for t in json.loads(payload.group(1))["texts"]))  # and intact once parsed

    def test_non_https_links_are_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = demo.build(Path(tmp) / "demo")
            state_path = root / "register" / "watch-state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["halcyon-dpa"]["open_alerts"][0]["issue_url"] = "javascript:alert(1)"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            data = dashboard.collect(root)
        alert = next(a for w in data["watches"] if w["id"] == "halcyon-dpa" for a in w["alerts"] if a["open"])
        self.assertIsNone(alert["issue_url"])


class RealRepository(unittest.TestCase):
    def test_this_repository_builds(self) -> None:
        data = dashboard.collect(ROOT)
        self.assertEqual(data["lint"]["errors"], [])
        self.assertIn("docket-data", dashboard.render(data))
        self.assertTrue(dashboard.build_ics(data).startswith("BEGIN:VCALENDAR\r\n"))

    def test_a_broken_register_still_builds_and_says_so(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "register").mkdir()
            (root / "register" / "watch-register.yaml").write_text("watches: [\n", encoding="utf-8")
            data = dashboard.collect(root)
        self.assertEqual(data["watches"], [])
        self.assertTrue(data["lint"]["errors"])

    def test_cli_writes_the_site(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(dashboard.main(["--demo", "--out", tmp]), 0)
            self.assertTrue((Path(tmp) / "index.html").stat().st_size > 50_000)
            self.assertTrue((Path(tmp) / "deadlines.ics").read_bytes().startswith(b"BEGIN:VCALENDAR\r\n"))


class NotifyLink(unittest.TestCase):
    def test_digest_links_the_docket_only_when_published(self) -> None:
        import os

        import notify

        old = os.environ.pop("DASHBOARD_URL", None)
        try:
            self.assertFalse(any("Docket" in line for line in notify.build_digest(ROOT)[1]))
            os.environ["DASHBOARD_URL"] = "https://example.github.io/terms-drift-monitor/"
            self.assertIn(
                "Docket (deadlines, redlines, calendar): https://example.github.io/terms-drift-monitor/",
                notify.build_digest(ROOT)[1],
            )
            os.environ["DASHBOARD_URL"] = "javascript:alert(1)"
            self.assertFalse(any("Docket" in line for line in notify.build_digest(ROOT)[1]))
        finally:
            os.environ.pop("DASHBOARD_URL", None)
            if old is not None:
                os.environ["DASHBOARD_URL"] = old


class Helpers(unittest.TestCase):
    def test_change_stats_counts_words(self) -> None:
        stats = dashboard.change_stats("# T\n\n## A\n\none two three\n", "# T\n\n## A\n\none two three four five\n")
        assert stats is not None
        self.assertEqual((stats["added"], stats["removed"], stats["sections"]), (5, 3, ["A"]))

    def test_a_diff_that_runs_out_of_time_leaves_the_page_buildable(self) -> None:
        with mock.patch.object(dashboard.difftool, "bounded", return_value=None):
            self.assertIsNone(dashboard.change_stats("a\n", "b\n"))

    def test_ics_escape_and_fold(self) -> None:
        self.assertEqual(dashboard._ics_escape("a, b; c\\ d\ne"), "a\\, b\\; c\\\\ d\\ne")
        folded = dashboard._ics_fold("SUMMARY:" + "é" * 80)
        self.assertTrue(all(len(part.encode("utf-8")) <= 75 for part in folded))
        self.assertEqual("".join(p[1:] if i else p for i, p in enumerate(folded)), "SUMMARY:" + "é" * 80)

    def test_repo_url_must_be_plain_before_it_reaches_the_bookmarklet(self) -> None:
        root = Path(__file__).resolve().parent
        for good in (
            "https://github.com/your-org/terms-drift-monitor",
            "https://github.com/your-org/terms-drift-monitor/",
            "https://ghe.example.com:8443/Team_1/repo.name",
        ):
            info = dashboard.repo_info(root, good)
            assert info is not None, good
            self.assertEqual(info["url"], good.rstrip("/"))
        for bad in (
            "http://github.com/o/r",
            "https://github.com",
            "https://github.com/o/r%22+alert(1)+%22",
            'https://github.com/o/r"',
            "https://github.com/o/r?x=1",
            "https://github.com/o/r#x",
            "https://github.com/o/r\nx",
            "https://user@github.com/o/r",
            "javascript:alert(1)",
        ):
            self.assertIsNone(dashboard.repo_info(root, bad), bad)


if __name__ == "__main__":
    unittest.main()
