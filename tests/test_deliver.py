"""Tests for delivering the built Docket to a firm drive (scripts/deliver.py).

No test touches the network: `deliver.http` is replaced by a recorder that answers
from a script, and the one test of `http` itself is refused before it would connect.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import deliver  # noqa: E402
import notify  # noqa: E402

JWT = "aaa.bbb.ccc"
TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "66666666-7777-8888-9999-000000000000"
SITE_ID = f"contoso.sharepoint.com,{TENANT},{CLIENT}"
PROVIDER = "projects/123456/locations/global/workloadIdentityPools/github/providers/terms-drift-monitor"
SP_ENV = {
    "DOCKET_DRIVE": "sharepoint",
    "DOCKET_SP_TENANT_ID": TENANT,
    "DOCKET_SP_CLIENT_ID": CLIENT,
    "DOCKET_SP_SITE": "https://contoso.sharepoint.com/sites/Docket",
    "DOCKET_SP_FOLDER": "Legal/Terms Drift Monitor",
    "DOCKET_SP_ASSERTION": JWT,
}
GD_ENV = {
    "DOCKET_DRIVE": "gdrive",
    "DOCKET_GD_PROVIDER": PROVIDER,
    "DOCKET_GD_SERVICE_ACCOUNT": "docket-uploader@firm-tools.iam.gserviceaccount.com",
    "DOCKET_GD_FOLDER_ID": "0AFolderIdFolderId",
    "DOCKET_GD_ASSERTION": JWT,
}
PAGE = b'<!doctype html><script type="application/json" id="docket-data">{}</script>'
ICS = b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"


class Recorder:
    """Stands in for deliver.http: records each call and answers by matching the URL."""

    def __init__(self, replies: list[tuple[str, dict[str, str], Any]]):
        self.replies = replies
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self, method: str, url: str, *, step: str, headers: Any = None, data: bytes | None = None
    ) -> tuple[dict[str, str], bytes]:
        self.calls.append({"method": method, "url": url, "step": step, "headers": dict(headers or {}), "data": data})
        for needle, reply_headers, body in self.replies:
            if needle in url:
                if isinstance(body, Exception):
                    raise body
                return reply_headers, json.dumps(body).encode()
        raise AssertionError(f"unexpected request: {method} {url}")


SP_REPLIES: list[tuple[str, dict[str, str], Any]] = [
    ("login.microsoftonline.com", {}, {"access_token": "sp-token"}),
    ("/sites/contoso.sharepoint.com:/sites/Docket", {}, {"id": SITE_ID}),
    (":/content", {}, {"id": "item"}),
]
GD_SESSION = "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id=xyz"


def gd_replies(existing: list[dict[str, str]]) -> list[tuple[str, dict[str, str], Any]]:
    return [
        ("sts.googleapis.com", {}, {"access_token": "federated"}),
        ("iamcredentials.googleapis.com", {}, {"accessToken": "gd-token"}),
        ("upload_id=xyz", {}, {"id": "file"}),
        ("/upload/drive/v3/files", {"location": GD_SESSION}, {}),
        ("/drive/v3/files?", {}, {"files": existing}),
    ]


class SiteCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name)
        (self.site / "index.html").write_bytes(PAGE)
        (self.site / "deadlines.ics").write_bytes(ICS)

    def run_main(self, env: dict[str, str], rec: Recorder, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(deliver, "http", rec),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = deliver.main(["--site", str(self.site), *extra], env)
        return rc, out.getvalue(), err.getvalue()


class Collect(SiteCase):
    def test_two_files_under_fixed_names_and_nothing_else(self) -> None:
        (self.site / "notes.txt").write_text("not for the drive")
        files = deliver.collect(self.site)
        self.assertEqual([(n, c) for n, c, _ in files], [(n, c) for n, c in deliver.FILES.values()])
        self.assertEqual(files[0][0], "Docket.html")
        self.assertEqual(files[0][2], PAGE)

    def test_the_calendar_is_optional_the_page_is_not(self) -> None:
        (self.site / "deadlines.ics").unlink()
        self.assertEqual([n for n, _, _ in deliver.collect(self.site)], ["Docket.html"])
        (self.site / "index.html").unlink()
        with self.assertRaisesRegex(deliver.DeliveryError, "no index.html"):
            deliver.collect(self.site)

    def test_refuses_a_page_the_dashboard_did_not_build(self) -> None:
        (self.site / "index.html").write_text("<html>something else</html>")
        with self.assertRaisesRegex(deliver.DeliveryError, "not a page built"):
            deliver.collect(self.site)

    def test_refuses_a_symlink(self) -> None:
        secret = self.site / "elsewhere"
        secret.write_bytes(PAGE)
        (self.site / "index.html").unlink()
        os.symlink(secret, self.site / "index.html")
        with self.assertRaisesRegex(deliver.DeliveryError, "symlink"):
            deliver.collect(self.site)

    def test_refuses_an_oversized_file(self) -> None:
        with mock.patch.object(deliver, "MAX_BYTES", 10), self.assertRaisesRegex(deliver.DeliveryError, "larger than"):
            deliver.collect(self.site)


class Http(unittest.TestCase):
    def test_refuses_any_host_off_the_list_before_connecting(self) -> None:
        with mock.patch.object(deliver._OPENER, "open", side_effect=AssertionError("connected")):
            for url in (
                "https://example.com/x",
                "http://graph.microsoft.com/v1.0/sites",
                "https://graph.microsoft.com.evil.example/x",
                "https://graph.microsoft.com:8443/x",
                "https://user@evil.example/graph.microsoft.com",
            ):
                with self.assertRaisesRegex(deliver.DeliveryError, "refusing to contact"):
                    deliver.http("GET", url, step="t")

    def test_never_follows_a_redirect(self) -> None:
        handler = deliver._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example/"))

    def test_errors_carry_the_provider_code_and_not_the_request(self) -> None:
        import urllib.error

        body = json.dumps(
            {"error": "invalid_client", "error_description": "AADSTS70021: No matching\r\n federated identity"}
        )
        err = urllib.error.HTTPError(
            "https://login.microsoftonline.com/t", 401, "Unauthorized", mock.Mock(), io.BytesIO(body.encode())
        )
        with (
            mock.patch.object(deliver._OPENER, "open", side_effect=err),
            self.assertRaises(deliver.DeliveryError) as ctx,
        ):
            deliver.http(
                "POST",
                "https://login.microsoftonline.com/t",
                step="SharePoint sign-in",
                data=b"client_assertion=" + JWT.encode(),
            )
        msg = str(ctx.exception)
        self.assertIn(
            "SharePoint sign-in: HTTP 401 (invalid_client — AADSTS70021: No matching federated identity)", msg
        )
        self.assertNotIn(JWT, msg)

    def test_explain_reads_both_error_shapes_and_survives_junk(self) -> None:
        google = json.dumps({"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "nope"}}).encode()
        self.assertEqual(deliver.explain(google), "403 — PERMISSION_DENIED — nope")
        self.assertEqual(deliver.explain(b"<html>"), "")
        self.assertEqual(deliver.explain(b"[1]"), "")
        self.assertLessEqual(len(deliver.explain(json.dumps({"error": "x" * 5000}).encode())), 300)


class SharePoint(SiteCase):
    def test_signs_in_with_the_github_token_and_replaces_both_files_in_place(self) -> None:
        rec = Recorder(SP_REPLIES)
        rc, out, _ = self.run_main(SP_ENV, rec)
        self.assertEqual(rc, 0, out)
        token, site, page, ics = rec.calls
        self.assertEqual(token["url"], f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token")
        form = urllib.parse.parse_qs(token["data"].decode())
        self.assertEqual(form["client_assertion"], [JWT])
        self.assertEqual(form["client_id"], [CLIENT])
        self.assertEqual(form["grant_type"], ["client_credentials"])
        self.assertEqual(form["scope"], ["https://graph.microsoft.com/.default"])
        self.assertEqual(
            site["url"], "https://graph.microsoft.com/v1.0/sites/contoso.sharepoint.com:/sites/Docket?$select=id"
        )
        base = f"https://graph.microsoft.com/v1.0/sites/{SITE_ID}/drive/root:/Legal/Terms%20Drift%20Monitor"
        self.assertEqual((page["method"], page["url"]), ("PUT", f"{base}/Docket.html:/content"))
        self.assertEqual(page["data"], PAGE)
        self.assertEqual(
            page["headers"], {"Authorization": "Bearer sp-token", "Content-Type": "text/html; charset=utf-8"}
        )
        self.assertEqual((ics["method"], ics["url"]), ("PUT", f"{base}/deadlines.ics:/content"))
        self.assertIn("SharePoint: delivered Docket.html", out)
        for secret in (JWT, "sp-token"):
            self.assertNotIn(secret, out)

    def test_a_site_id_skips_the_lookup_and_no_folder_means_the_library_root(self) -> None:
        rec = Recorder(SP_REPLIES)
        rc, _, _ = self.run_main({**SP_ENV, "DOCKET_SP_SITE": SITE_ID, "DOCKET_SP_FOLDER": ""}, rec)
        self.assertEqual(rc, 0)
        self.assertEqual(len(rec.calls), 3)
        self.assertEqual(
            rec.calls[1]["url"], f"https://graph.microsoft.com/v1.0/sites/{SITE_ID}/drive/root:/Docket.html:/content"
        )

    def test_the_tenant_root_site_is_addressed_by_host_alone(self) -> None:
        rec = Recorder([SP_REPLIES[0], ("/sites/contoso.sharepoint.com?", {}, {"id": SITE_ID}), SP_REPLIES[2]])
        rc, _, _ = self.run_main({**SP_ENV, "DOCKET_SP_SITE": "contoso.sharepoint.com"}, rec)
        self.assertEqual(rc, 0)

    def test_bad_configuration_is_refused_before_any_request(self) -> None:
        for key, value, needle in (
            ("DOCKET_SP_TENANT_ID", "", "DOCKET_SP_TENANT_ID is not set"),
            ("DOCKET_SP_TENANT_ID", "common/../x", "DOCKET_SP_TENANT_ID does not look like"),
            ("DOCKET_SP_CLIENT_ID", "my-app", "DOCKET_SP_CLIENT_ID does not look like"),
            ("DOCKET_SP_SITE", "evil.example/sites/Docket", "DOCKET_SP_SITE does not look like"),
            ("DOCKET_SP_SITE", "contoso.sharepoint.com/sites/Docket/../../x", "DOCKET_SP_SITE does not look like"),
            ("DOCKET_SP_SITE", "contoso.sharepoint.com/sites/..", "DOCKET_SP_SITE does not look like"),
            ("DOCKET_SP_FOLDER", "Legal/../../Other", "DOCKET_SP_FOLDER"),
            ("DOCKET_SP_FOLDER", "Legal//Docket", "DOCKET_SP_FOLDER"),
            ("DOCKET_SP_FOLDER", "Legal/a:b", "DOCKET_SP_FOLDER"),
            ("DOCKET_SP_ASSERTION", "", "did not pass a GitHub identity token"),
        ):
            rec = Recorder([])
            rc, out, _ = self.run_main({**SP_ENV, key: value}, rec)
            self.assertEqual(rc, 1, (key, value))
            self.assertIn(needle, out)
            self.assertEqual(rec.calls, [], (key, value))

    def test_a_refused_sign_in_fails_the_run_and_uploads_nothing(self) -> None:
        rec = Recorder([("login.microsoftonline.com", {}, deliver.DeliveryError("SharePoint sign-in: HTTP 401"))])
        rc, out, err = self.run_main(SP_ENV, rec)
        self.assertEqual(rc, 1)
        self.assertIn("NOT delivered — SharePoint sign-in: HTTP 401", out)
        self.assertIn("SharePoint delivery failed", err)
        self.assertEqual(len(rec.calls), 1)


class GoogleDrive(SiteCase):
    def test_exchanges_the_token_then_creates_the_files_the_first_time(self) -> None:
        rec = Recorder(gd_replies([]))
        rc, out, _ = self.run_main(GD_ENV, rec)
        self.assertEqual(rc, 0, out)
        sts, sa, find, start, put = rec.calls[:5]
        exchange = json.loads(sts["data"])
        self.assertEqual(exchange["audience"], f"//iam.googleapis.com/{PROVIDER}")
        self.assertEqual(exchange["subjectToken"], JWT)
        self.assertIn("docket-uploader@firm-tools.iam.gserviceaccount.com:generateAccessToken", sa["url"])
        self.assertEqual(sa["headers"]["Authorization"], "Bearer federated")
        self.assertEqual(json.loads(sa["data"])["scope"], ["https://www.googleapis.com/auth/drive"])
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(find["url"]).query)
        self.assertEqual(q["q"], ["'0AFolderIdFolderId' in parents and name = 'Docket.html' and trashed = false"])
        self.assertEqual(q["supportsAllDrives"], ["true"])
        self.assertEqual(start["method"], "POST")
        self.assertEqual(
            start["url"], "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&supportsAllDrives=true"
        )
        self.assertEqual(
            json.loads(start["data"]),
            {"name": "Docket.html", "parents": ["0AFolderIdFolderId"], "mimeType": "text/html"},
        )
        self.assertEqual(start["headers"]["Authorization"], "Bearer gd-token")
        self.assertEqual((put["method"], put["url"], put["data"]), ("PUT", GD_SESSION, PAGE))
        self.assertNotIn("Authorization", put["headers"])  # the session URL is the credential
        self.assertEqual(len(rec.calls), 8)  # 2 sign-in + (find, start, put) per file
        for secret in (JWT, "federated", "gd-token"):
            self.assertNotIn(secret, out)

    def test_updates_the_same_file_afterwards_so_the_synced_copy_is_replaced(self) -> None:
        rec = Recorder(gd_replies([{"id": "1ExistingFileId"}]))
        rc, _, _ = self.run_main({**GD_ENV, "DOCKET_GD_PROVIDER": f"//iam.googleapis.com/{PROVIDER}"}, rec)
        self.assertEqual(rc, 0)
        start = rec.calls[3]
        self.assertEqual(start["method"], "PATCH")
        self.assertEqual(
            start["url"],
            "https://www.googleapis.com/upload/drive/v3/files/1ExistingFileId?uploadType=resumable&supportsAllDrives=true",
        )
        self.assertEqual(json.loads(start["data"]), {"mimeType": "text/html"})
        self.assertEqual(json.loads(rec.calls[0]["data"])["audience"], f"//iam.googleapis.com/{PROVIDER}")

    def test_two_files_with_the_name_stop_the_delivery_rather_than_guess(self) -> None:
        rec = Recorder(gd_replies([{"id": "1ExistingFileId"}, {"id": "1AnotherFileId"}]))
        rc, out, _ = self.run_main(GD_ENV, rec)
        self.assertEqual(rc, 1)
        self.assertIn("more than one file has that name", out)
        self.assertFalse([c for c in rec.calls if "/upload/" in c["url"]])

    def test_no_upload_session_is_a_failure(self) -> None:
        replies: list[tuple[str, dict[str, str], Any]] = [
            r if "/upload/drive/v3/files" not in r[0] else (r[0], {}, {}) for r in gd_replies([])
        ]
        rc, out, _ = self.run_main(GD_ENV, Recorder(replies))
        self.assertEqual(rc, 1)
        self.assertIn("did not open an upload session", out)

    def test_bad_configuration_is_refused_before_any_request(self) -> None:
        for key, value in (
            ("DOCKET_GD_PROVIDER", "projects/my-project/locations/global/workloadIdentityPools/p/providers/q"),
            ("DOCKET_GD_PROVIDER", PROVIDER + "/../x"),
            ("DOCKET_GD_SERVICE_ACCOUNT", "someone@gmail.com"),
            ("DOCKET_GD_FOLDER_ID", "abc' or name contains '"),
            ("DOCKET_GD_FOLDER_ID", ""),
            ("DOCKET_GD_ASSERTION", "not a token"),
        ):
            rec = Recorder([])
            rc, _, _ = self.run_main({**GD_ENV, key: value}, rec)
            self.assertEqual(rc, 1, (key, value))
            self.assertEqual(rec.calls, [], (key, value))


class Main(SiteCase):
    def test_off_by_default(self) -> None:
        rec = Recorder([])
        rc, out, _ = self.run_main({}, rec)
        self.assertEqual((rc, rec.calls), (0, []))
        self.assertIn("nothing to deliver", out)

    def test_an_unknown_drive_is_an_error_not_a_silent_skip(self) -> None:
        rc, _, err = self.run_main({"DOCKET_DRIVE": "sharepoint, dropbox"}, Recorder([]))
        self.assertEqual(rc, 1)
        self.assertIn("unknown drive", err)

    def test_both_drives_and_one_failing_does_not_stop_the_other(self) -> None:
        replies = [
            ("login.microsoftonline.com", {}, deliver.DeliveryError("SharePoint sign-in: HTTP 503")),
            *gd_replies([]),
        ]
        rec = Recorder(replies)
        rc, out, _ = self.run_main({**SP_ENV, **GD_ENV, "DOCKET_DRIVE": "SharePoint, gdrive, sharepoint"}, rec)
        self.assertEqual(rc, 1)
        self.assertIn("SharePoint: NOT delivered", out)
        self.assertIn("Google Drive: delivered Docket.html", out)
        self.assertEqual(out.count("SharePoint:"), 1)  # a drive named twice is delivered once

    def test_dry_run_checks_the_configuration_and_contacts_nothing(self) -> None:
        env = {
            **SP_ENV,
            **GD_ENV,
            "DOCKET_DRIVE": "sharepoint,gdrive",
            "DOCKET_SP_ASSERTION": "",
            "DOCKET_GD_ASSERTION": "",
        }
        rec = Recorder([])
        rc, out, _ = self.run_main(env, rec, "--dry-run")
        self.assertEqual((rc, rec.calls), (0, []))
        self.assertIn("SharePoint: would deliver Docket.html", out)
        self.assertIn("Google Drive: would deliver", out)
        rc, out, _ = self.run_main({**env, "DOCKET_GD_FOLDER_ID": ""}, rec, "--dry-run")
        self.assertEqual(rc, 1)

    def test_a_real_build_is_accepted(self) -> None:
        import dashboard

        with tempfile.TemporaryDirectory() as tmp:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dashboard.main(["--demo", "--out", tmp]), 0)
            self.assertEqual([n for n, _, _ in deliver.collect(Path(tmp))], ["Docket.html", "deadlines.ics"])


class NotifyPointer(unittest.TestCase):
    def test_messages_point_at_the_synced_copy_when_there_is_no_address(self) -> None:
        with mock.patch.dict(os.environ, {"DOCKET_DRIVE": "sharepoint"}, clear=False):
            os.environ.pop("DASHBOARD_URL", None)
            (line,) = notify.docket_lines()
            self.assertIn("open your synced Docket.html", line)
            os.environ["DASHBOARD_URL"] = "https://docket.example/"
            self.assertEqual(notify.docket_lines(), ["Docket (deadlines, redlines, calendar): https://docket.example/"])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DASHBOARD_URL", None)
            os.environ.pop("DOCKET_DRIVE", None)
            self.assertEqual(notify.docket_lines(), [])


if __name__ == "__main__":
    unittest.main()
