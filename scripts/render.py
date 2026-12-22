#!/usr/bin/env python3
"""Fetch a page with a headless browser and save the rendered DOM.

For watches with `document.fetch: rendered` — pages whose text is injected by
JavaScript (many subprocessor lists and trust-centre pages), where curl returns
an empty shell. The saved HTML goes through scripts/normalize.py exactly like a
curl fetch, so the selector and hashing rules are identical.

Usage: python3 scripts/render.py URL OUT_FILE

Prints one JSON object on stdout: {"effective_url": ..., "renderer": ...}.
Exits non-zero with a one-line reason on stderr on failure.

Requires `pip install -r requirements-render.txt` and `playwright install
chromium`. The Playwright version pins the browser build, and is recorded in
each snapshot's meta so a browser upgrade re-baselines instead of alerting.

TERMS_DRIFT_MONITOR_BROWSER_PATH may point at an existing Chrome/Chromium binary
(local testing); production should use the pinned bundled build.

The page is untrusted. The browser runs with a fresh profile, downloads and
permissions denied, non-http(s) navigations refused, and a hard time limit;
the workflow runs it in a job with no write token and no secrets.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from importlib import metadata

NAV_TIMEOUT_MS = 45_000
SETTLE_TIMEOUT_MS = 15_000
MAX_HTML_BYTES = 25 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; TermsDriftMonitor/1.0; headless)"
# The curl path refuses any non-https redirect (`--proto-redir =https`); the browser
# path must match it, so an https page cannot silently downgrade to http. data:/blob:
# stay allowed for JavaScript that builds content locally without leaving the page.
# That covers the whole redirect chain, not only where it ends (see watch_redirects).
ALLOWED_SCHEMES = ("https", "data", "blob")


def scheme_allowed(url: str) -> bool:
    return url.split(":", 1)[0].lower() in ALLOWED_SCHEMES


def renderer_id() -> str:
    try:
        return f"playwright=={metadata.version('playwright')}"
    except metadata.PackageNotFoundError:
        return "playwright==unknown"


def render(url: str, out_path: str) -> dict[str, str]:
    from playwright.sync_api import sync_playwright

    binary = os.environ.get("TERMS_DRIFT_MONITOR_BROWSER_PATH") or None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=binary)
        try:
            ctx = browser.new_context(user_agent=USER_AGENT, accept_downloads=False, service_workers="block")
            page = ctx.new_page()

            def guard(route):
                if scheme_allowed(route.request.url):
                    route.continue_()
                else:
                    route.abort()

            page.route("**/*", guard)

            # The route guard never sees the later hops of a server redirect: Playwright hands
            # it only the first request of a chain. So https -> http -> https would go out in
            # the clear, come back on https, and pass the final-URL check below — where curl's
            # --proto-redir =https stops at the http hop. Every hop does raise a request event.
            insecure_hops: list[bool] = []

            def watch_redirects(request):
                if request.redirected_from is None or scheme_allowed(request.url):
                    return
                if not request.is_navigation_request():
                    return
                try:
                    in_main_frame = request.frame == page.main_frame
                except Exception:  # the frame of a navigation request is not always available
                    in_main_frame = True
                if in_main_frame:
                    insecure_hops.append(True)

            page.on("request", watch_redirects)
            response = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if response is not None and response.status >= 400:
                raise RuntimeError(f"HTTP {response.status}")
            # A page that never goes network-idle still has a DOM worth reading.
            with contextlib.suppress(Exception):
                page.wait_for_load_state("networkidle", timeout=SETTLE_TIMEOUT_MS)
            # Mirror curl's --proto-redir =https: a redirect that lands off https is a failure,
            # never a snapshot of the downgraded page (registered URLs are always https).
            # Checked after the settle, so a script or meta-refresh hop off https after load
            # is caught too — otherwise the tab lands on chrome-error:// and that error page
            # gets snapshotted as a successful fetch, which can raise a false drift alert.
            if insecure_hops:
                raise RuntimeError("navigation was redirected through a non-https URL")
            if not page.url.lower().startswith("https://"):
                raise RuntimeError("navigation left https")
            html = page.content().encode("utf-8")
            if len(html) > MAX_HTML_BYTES:
                raise RuntimeError(f"rendered page exceeds {MAX_HTML_BYTES} bytes")
            effective = page.url
        finally:
            browser.close()
    with open(out_path, "wb") as f:
        f.write(html)
    return {"effective_url": effective, "renderer": renderer_id()}


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: render.py URL OUT_FILE", file=sys.stderr)
        return 2
    url, out_path = sys.argv[1], sys.argv[2]
    if not url.lower().startswith("https://"):
        print("only https URLs are rendered", file=sys.stderr)
        return 2
    try:
        info = render(url, out_path)
    except ImportError:
        print("playwright is not installed — pip install -r requirements-render.txt", file=sys.stderr)
        return 3
    except Exception as e:
        print(" ".join(str(e).split())[:300] or type(e).__name__, file=sys.stderr)
        return 1
    json.dump(info, sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
