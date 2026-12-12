#!/usr/bin/env python3
"""Deliver the built Docket to a firm drive, so it never has to be downloaded again.

The `dashboard` workflow builds the page; this script overwrites ONE fixed file with
it in SharePoint / OneDrive and/or Google Drive. The drive's desktop sync client then
keeps a local copy fresh on each lawyer's machine: they bookmark that file once.

  python scripts/deliver.py --site DIR            upload DIR/index.html (+ deadlines.ics)
  python scripts/deliver.py --site DIR --dry-run  say what would go where; no network

Switched on by environment (GitHub Actions *variables* — none of these is a secret):
  DOCKET_DRIVE               "sharepoint", "gdrive", or both separated by a comma
  DOCKET_SP_TENANT_ID        Entra tenant id (GUID) or verified domain
  DOCKET_SP_CLIENT_ID        application (client) id of the app registration
  DOCKET_SP_SITE             e.g. contoso.sharepoint.com/sites/Docket  (or a Graph site id)
  DOCKET_SP_FOLDER           optional folder inside the site's document library
  DOCKET_GD_PROVIDER         projects/<number>/locations/global/workloadIdentityPools/<pool>/providers/<provider>
  DOCKET_GD_SERVICE_ACCOUNT  the service account that is a member of the shared drive
  DOCKET_GD_FOLDER_ID        id of the folder (in a shared drive) to write into

There is no stored credential. The workflow asks GitHub for a short-lived OIDC token
per drive and passes it in DOCKET_SP_ASSERTION / DOCKET_GD_ASSERTION; the drive's
identity provider exchanges it for an access token only if it was issued to this
repository's default branch (docs/setup-checklist.md, docs/hardening.md).

What this script will and will not do:
  * It uploads exactly two files under fixed names, Docket.html and deadlines.ics,
    and refuses to upload an index.html that is not a built Docket.
  * It talks only to the identity and drive hosts listed in ALLOWED_HOSTS, over
    https, and never follows a redirect (a bearer token must not be replayed elsewhere).
  * It never prints a token. Errors carry the provider's error code, not the request.

Standard library only: the job that holds the identity token installs nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

# built file -> (name in the drive, content type). Nothing else is ever uploaded.
FILES: dict[str, tuple[str, str]] = {
    "index.html": ("Docket.html", "text/html; charset=utf-8"),
    "deadlines.ics": ("deadlines.ics", "text/calendar; charset=utf-8"),
}
DOCKET_MARKER = b'id="docket-data"'  # every page scripts/dashboard.py builds carries this
MAX_BYTES = 200 * 1024 * 1024  # under Graph's 250 MB single-request limit

ALLOWED_HOSTS = frozenset(
    {
        "login.microsoftonline.com",
        "graph.microsoft.com",
        "sts.googleapis.com",
        "iamcredentials.googleapis.com",
        "www.googleapis.com",
    }
)
GRAPH = "https://graph.microsoft.com/v1.0"
DRIVE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"

GUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
DOMAIN = r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
SP_HOST = r"[a-z0-9-]+\.sharepoint\.com"
SP_SITE_RE = re.compile(rf"(?:https://)?({SP_HOST})((?:/(?:sites|teams)/[A-Za-z0-9][A-Za-z0-9._-]*)?)/?", re.IGNORECASE)
SP_SITE_ID_RE = re.compile(rf"{SP_HOST},{GUID},{GUID}", re.IGNORECASE)
SP_BAD_SEGMENT = re.compile(r'["*:<>?\\|\x00-\x1f\x7f]')
GD_PROVIDER_RE = re.compile(
    r"(?://iam\.googleapis\.com/)?(projects/\d+/locations/global/workloadIdentityPools/[a-z0-9-]+/providers/[a-z0-9-]+)"
)
GD_SERVICE_ACCOUNT_RE = re.compile(r"[a-z0-9-]+@[a-z0-9-]+\.iam\.gserviceaccount\.com")
GD_FOLDER_RE = re.compile(r"[A-Za-z0-9_-]{10,}")
JWT_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class DeliveryError(Exception):
    """A delivery that did not happen, with a message that is safe to print."""


# --- http ---------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> urllib.request.Request | None:
        return None  # a 3xx then surfaces as an HTTPError instead of being followed


_OPENER = urllib.request.build_opener(_NoRedirect)


def explain(body: bytes) -> str:
    """The provider's own error code and message, shortened; never the request."""
    try:
        doc = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return ""
    if not isinstance(doc, dict):
        return ""
    err = doc.get("error")
    if isinstance(err, dict):
        parts = [err.get("code"), err.get("status"), err.get("message")]
    else:
        parts = [err, doc.get("error_description")]
    text = " — ".join(str(p) for p in parts if p)
    return re.sub(r"\s+", " ", text)[:300]


def http(
    method: str, url: str, *, step: str, headers: Mapping[str, str] | None = None, data: bytes | None = None
) -> tuple[dict[str, str], bytes]:
    """One https request to an allow-listed host. Returns (lower-cased headers, body)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.port not in (None, 443):
        raise DeliveryError(f"{step}: refusing to contact {parts.hostname or 'an unnamed host'}")
    req = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
    try:
        with _OPENER.open(req, timeout=120) as resp:
            return {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        why = explain(e.read())
        raise DeliveryError(f"{step}: HTTP {e.code}" + (f" ({why})" if why else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise DeliveryError(f"{step}: {type(e).__name__}") from None


def as_json(body: bytes, step: str) -> dict[str, Any]:
    try:
        doc = json.loads(body.decode("utf-8"))
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        raise DeliveryError(f"{step}: the reply was not a JSON object")
    return doc


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- what is delivered ----------------------------------------------------------


def collect(site: Path) -> list[tuple[str, str, bytes]]:
    """[(drive name, content type, bytes)] for the built page and its calendar feed."""
    out: list[tuple[str, str, bytes]] = []
    for built, (name, ctype) in FILES.items():
        path = site / built
        if path.is_symlink():
            raise DeliveryError(f"{built} is a symlink; refusing to upload it")
        if not path.is_file():
            if built == "index.html":
                raise DeliveryError(f"no index.html in {site}: build the page first (scripts/dashboard.py --out)")
            continue
        if path.stat().st_size > MAX_BYTES:
            raise DeliveryError(f"{built} is larger than {MAX_BYTES // (1024 * 1024)} MB; not uploading it")
        data = path.read_bytes()
        if built == "index.html" and DOCKET_MARKER not in data:
            raise DeliveryError("index.html is not a page built by scripts/dashboard.py; refusing to upload it")
        out.append((name, ctype, data))
    return out


def need(env: Mapping[str, str], key: str, pattern: re.Pattern[str] | str, what: str) -> str:
    value = (env.get(key) or "").strip()
    if not value:
        raise DeliveryError(f"{key} is not set ({what})")
    m = re.fullmatch(pattern, value)
    if not m:
        raise DeliveryError(f"{key} does not look like {what}")
    return value


def assertion(env: Mapping[str, str], key: str) -> str:
    value = (env.get(key) or "").strip()
    if not JWT_RE.fullmatch(value):
        raise DeliveryError(f"{key} is missing: the workflow did not pass a GitHub identity token for this drive")
    return value


# --- SharePoint / OneDrive (Microsoft Graph) --------------------------------------


def sharepoint_folder(raw: str) -> list[str]:
    trimmed = raw.strip().strip("/")
    segments = trimmed.split("/") if trimmed else []
    for s in segments:
        if not s or s in (".", "..") or s != s.strip() or len(s) > 128 or SP_BAD_SEGMENT.search(s):
            raise DeliveryError("DOCKET_SP_FOLDER has a folder name SharePoint would not accept")
    return segments


def sharepoint_config(env: Mapping[str, str]) -> dict[str, Any]:
    return {
        "tenant": need(env, "DOCKET_SP_TENANT_ID", rf"{GUID}|{DOMAIN}", "a tenant id or domain"),
        "client": need(env, "DOCKET_SP_CLIENT_ID", GUID, "an application (client) id"),
        "site": need(
            env,
            "DOCKET_SP_SITE",
            rf"{SP_SITE_ID_RE.pattern}|{SP_SITE_RE.pattern}",
            "a SharePoint site such as contoso.sharepoint.com/sites/Docket",
        ),
        "folder": sharepoint_folder(env.get("DOCKET_SP_FOLDER") or ""),
    }


def sharepoint_token(cfg: Mapping[str, Any], jwt: str) -> str:
    form = urllib.parse.urlencode(
        {
            "grant_type": "client_credentials",
            "client_id": cfg["client"],
            "scope": "https://graph.microsoft.com/.default",
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": jwt,
        }
    ).encode("ascii")
    step = "SharePoint sign-in"
    _, body = http(
        "POST",
        f"https://login.microsoftonline.com/{urllib.parse.quote(cfg['tenant'], safe='')}/oauth2/v2.0/token",
        step=step,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=form,
    )
    token = as_json(body, step).get("access_token")
    if not isinstance(token, str) or not token:
        raise DeliveryError(f"{step}: no access token in the reply")
    return token


def sharepoint_site_id(cfg: Mapping[str, Any], token: str) -> str:
    site = cfg["site"]
    if SP_SITE_ID_RE.fullmatch(site):
        return str(site)
    m = SP_SITE_RE.fullmatch(site)
    assert m  # sharepoint_config matched it
    host, path = m.group(1).lower(), m.group(2)
    step = "SharePoint site lookup"
    address = f"{host}:{urllib.parse.quote(path)}" if path else host
    _, body = http("GET", f"{GRAPH}/sites/{address}?$select=id", step=step, headers=bearer(token))
    site_id = as_json(body, step).get("id")
    if not isinstance(site_id, str) or not SP_SITE_ID_RE.fullmatch(site_id):
        raise DeliveryError(f"{step}: no site id in the reply")
    return site_id


def deliver_sharepoint(env: Mapping[str, str], files: list[tuple[str, str, bytes]]) -> None:
    cfg = sharepoint_config(env)
    token = sharepoint_token(cfg, assertion(env, "DOCKET_SP_ASSERTION"))
    site_id = urllib.parse.quote(sharepoint_site_id(cfg, token), safe=",")
    for name, ctype, data in files:
        path = "/".join(urllib.parse.quote(s, safe="") for s in [*cfg["folder"], name])
        # PUT to a path replaces the file in place: same item, so sync clients update the copy they have.
        http(
            "PUT",
            f"{GRAPH}/sites/{site_id}/drive/root:/{path}:/content",
            step=f"SharePoint upload of {name}",
            headers={**bearer(token), "Content-Type": ctype},
            data=data,
        )


# --- Google Drive ---------------------------------------------------------------


def gdrive_config(env: Mapping[str, str]) -> dict[str, str]:
    provider = need(env, "DOCKET_GD_PROVIDER", GD_PROVIDER_RE, "a workload identity provider resource name")
    m = GD_PROVIDER_RE.fullmatch(provider)
    assert m
    return {
        "provider": m.group(1),
        "service_account": need(env, "DOCKET_GD_SERVICE_ACCOUNT", GD_SERVICE_ACCOUNT_RE, "a service account email"),
        "folder": need(env, "DOCKET_GD_FOLDER_ID", GD_FOLDER_RE, "a Drive folder id"),
    }


def gdrive_token(cfg: Mapping[str, str], jwt: str) -> str:
    """GitHub token -> federated token (STS) -> a Drive-scoped token for the service account."""
    step = "Google sign-in"
    _, body = http(
        "POST",
        "https://sts.googleapis.com/v1/token",
        step=step,
        headers={"Content-Type": "application/json"},
        data=json.dumps(
            {
                "audience": f"//iam.googleapis.com/{cfg['provider']}",
                "grantType": "urn:ietf:params:oauth:grant-type:token-exchange",
                "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
                "scope": "https://www.googleapis.com/auth/cloud-platform",
                "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt",
                "subjectToken": jwt,
            }
        ).encode("utf-8"),
    )
    federated = as_json(body, step).get("access_token")
    if not isinstance(federated, str) or not federated:
        raise DeliveryError(f"{step}: no access token in the reply")
    step = "Google service-account token"
    account = urllib.parse.quote(cfg["service_account"], safe="@")
    _, body = http(
        "POST",
        f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{account}:generateAccessToken",
        step=step,
        headers={**bearer(federated), "Content-Type": "application/json"},
        # Full Drive scope, but the account can only reach what was shared with it: one folder.
        data=json.dumps({"scope": ["https://www.googleapis.com/auth/drive"], "lifetime": "600s"}).encode("utf-8"),
    )
    token = as_json(body, step).get("accessToken")
    if not isinstance(token, str) or not token:
        raise DeliveryError(f"{step}: no access token in the reply")
    return token


def gdrive_find(cfg: Mapping[str, str], token: str, name: str) -> str | None:
    """The id of the file called `name` in the folder, None if there is none yet."""
    step = f"Google Drive lookup of {name}"
    query = urllib.parse.urlencode(
        {
            "q": f"'{cfg['folder']}' in parents and name = '{name}' and trashed = false",
            "fields": "files(id)",
            "pageSize": "10",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
    )
    _, body = http("GET", f"{DRIVE}/files?{query}", step=step, headers=bearer(token))
    found = as_json(body, step).get("files") or []
    if len(found) > 1:
        # Drive allows two files with one name. Updating a guess would leave lawyers reading the other one.
        raise DeliveryError(f"{step}: more than one file has that name in the folder; delete the extras")
    if not found:
        return None
    file_id = found[0].get("id") if isinstance(found[0], dict) else None
    if not isinstance(file_id, str) or not GD_FOLDER_RE.fullmatch(file_id):
        raise DeliveryError(f"{step}: no usable file id in the reply")
    return file_id


def gdrive_upload(cfg: Mapping[str, str], token: str, name: str, ctype: str, data: bytes) -> None:
    """Replace the file's content in place (same id, so sync clients update), or create it once."""
    step = f"Google Drive upload of {name}"
    file_id = gdrive_find(cfg, token, name)
    mime = ctype.split(";")[0]
    meta: dict[str, Any] = {"mimeType": mime}
    if file_id:
        method, url = "PATCH", f"{DRIVE_UPLOAD}/files/{file_id}"
    else:
        method, url = "POST", f"{DRIVE_UPLOAD}/files"
        meta = {"name": name, "parents": [cfg["folder"]], **meta}
    # Resumable upload sent in one piece: the simple upload types stop at 5 MB.
    headers, _ = http(
        method,
        f"{url}?uploadType=resumable&supportsAllDrives=true",
        step=step,
        headers={**bearer(token), "Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": mime},
        data=json.dumps(meta).encode("utf-8"),
    )
    session = headers.get("location")
    if not session:
        raise DeliveryError(f"{step}: Drive did not open an upload session")
    http("PUT", session, step=step, headers={"Content-Type": mime}, data=data)


def deliver_gdrive(env: Mapping[str, str], files: list[tuple[str, str, bytes]]) -> None:
    cfg = gdrive_config(env)
    token = gdrive_token(cfg, assertion(env, "DOCKET_GD_ASSERTION"))
    for name, ctype, data in files:
        gdrive_upload(cfg, token, name, ctype, data)


# --- entry point ------------------------------------------------------------------

Deliverer = Callable[[Mapping[str, str], list[tuple[str, str, bytes]]], None]
DRIVES: dict[str, tuple[str, Deliverer, Callable[[Mapping[str, str]], Any]]] = {
    "sharepoint": ("SharePoint", deliver_sharepoint, sharepoint_config),
    "gdrive": ("Google Drive", deliver_gdrive, gdrive_config),
}


def drives_wanted(env: Mapping[str, str]) -> list[str]:
    wanted = [d.strip().lower() for d in (env.get("DOCKET_DRIVE") or "").split(",") if d.strip()]
    unknown = [d for d in wanted if d not in DRIVES]
    if unknown:
        raise DeliveryError(f"DOCKET_DRIVE names an unknown drive; use {' or '.join(DRIVES)}")
    return list(dict.fromkeys(wanted))


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", required=True, help="directory scripts/dashboard.py --out wrote")
    ap.add_argument("--dry-run", action="store_true", help="check the configuration and the files; contact nothing")
    args = ap.parse_args(argv)
    env = os.environ if env is None else env
    try:
        wanted = drives_wanted(env)
        files = collect(Path(args.site))
    except DeliveryError as e:
        print(f"not delivered: {e}", file=sys.stderr)
        return 1
    if not wanted:
        print("DOCKET_DRIVE is not set: nothing to deliver.")
        return 0
    listing = ", ".join(f"{name} ({len(data) / 1024:.0f} KB)" for name, _, data in files)
    failed = 0
    for key in wanted:
        label, send, check = DRIVES[key]
        try:
            if args.dry_run:
                check(env)
                print(f"- {label}: would deliver {listing} (dry run)")
            else:
                send(env, files)
                print(f"- {label}: delivered {listing}")
        except DeliveryError as e:  # one drive failing must not stop the other
            failed += 1
            print(f"- {label}: NOT delivered — {e}")
            print(f"{label} delivery failed: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
