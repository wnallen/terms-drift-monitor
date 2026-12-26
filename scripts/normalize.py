#!/usr/bin/env python3
"""Deterministic normalizer for watched terms documents.

Same input bytes + same options -> byte-identical output text, always. This is
what makes snapshot hashes comparable across runs: the model never performs
normalization, it only interprets diffs AFTER this pipeline says the content
changed.

Stdlib-only for HTML/plain text. PDF extraction needs `pypdf` (the daily check
installs the version pinned in requirements-dev.txt; the reviewing agent never normalizes).

Usage:
    python3 scripts/normalize.py RAW_FILE [--format html|pdf|text]
                                 [--select SELECTOR] [--charset NAME]
                                 [--meta META_JSON] > normalized.md

`--select` restricts HTML extraction to the element(s) matching a simple
selector (`main`, `#terms`, `.legal-body`, `article.dpa`, `div#content.wide`).
When given, it must match at least once or the script exits non-zero: a
selector that stops matching means the page was restructured, which the run
treats as a fetch failure rather than a silent re-baseline.

`--meta` writes a JSON sidecar describing exactly how the text was produced
(normalizer version, format, charset, selector, extractor version, sha256).
Two snapshots are hash-comparable only when those fields agree.

Format is auto-detected from content when --format is omitted.
"""

from __future__ import annotations

import argparse
import codecs
import hashlib
import io
import json
import re
import sys
from html.parser import HTMLParser
from typing import Any

# Bump when the output of this script changes for the same input. Recorded in
# every snapshot's meta; the run re-baselines (instead of alerting) when the
# previous snapshot was produced by a different version.
NORMALIZER_VERSION = "5"

# Elements whose entire subtree is never document content — dropped wherever
# they appear. A dropped element must be closed by its own end tag. One that is
# not (an unclosed <label>, a truncated page) is NOT allowed to swallow what
# follows: when an enclosing element closes first, or the input ends, the
# element is treated as transparent and its text is kept (see Extractor). A
# missed drop adds noise to a snapshot; a runaway drop hides terms.
DROP_ALWAYS = {
    "script",
    "style",
    # The browser-tab <title> is chrome, not document text. Kept, it would satisfy
    # check.py's document.title identity check on any page that merely carries the
    # right tab title, and a tab-title tweak would read as a change to the terms.
    "title",
    "noscript",
    "template",
    "svg",
    "iframe",
    "canvas",
    "nav",
    "aside",
    "form",
    "button",
    "select",
    "label",
    "dialog",
    "menu",
    "video",
    "audio",
    "picture",
}
# Page chrome — dropped only OUTSIDE a content region. Inside <main>/<article>
# (or the selected element) an HTML5 <header> routinely carries the document
# title and "Effective: ..." date, and a <footer> its version note.
DROP_CHROME = {"header", "footer"}
# Raw-text elements: their content is code, never prose, so an unclosed one is discarded.
DROP_RAW = {"script", "style"}
# Dropped elements that hold no visible prose in a browser either. Left unclosed they
# are discarded like DROP_RAW (a browser would not show what follows), but the text
# lost that way is counted. Every other dropped element is "furniture" that CAN hold
# prose (an <aside> with a carve-out, a <form> wrapping a whole page).
DROP_SILENT = DROP_RAW | {"title", "noscript", "template", "svg", "iframe", "canvas", "video", "audio", "picture"}
# A page with more unclosed dropped elements than this is not worth guessing at.
MAX_REOPENED = 200
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BLOCK_END = {
    "p",
    "div",
    "section",
    "article",
    "main",
    "ul",
    "ol",
    "table",
    "thead",
    "tbody",
    "blockquote",
    "pre",
    "figure",
    "figcaption",
    "details",
    "summary",
    "dl",
    "dd",
    "address",
    "header",
    "footer",
}
MAIN_REGIONS = {"main", "article"}
# ARIA landmark roles, treated like the elements they stand in for: role="main" marks a
# content region, navigation/search are dropped wherever they appear (like <nav>), and
# banner/contentinfo only outside a content region (like <header>/<footer>).
ROLE_REGION = "main"
ROLE_DROP_ALWAYS = {"navigation", "search"}
ROLE_DROP_CHROME = {"banner", "contentinfo"}
# Fallback furniture — applied ONLY when the register gives no selector. Many sites put a
# sub-navigation or breadcrumb inside <main> as a plain <div>/<ul>, where none of the rules
# above can see it, so a menu edit would read as a change to the terms. A container whose
# id or class carries one of these words (whole word between "-"/"_" separators, so
# "m-subnav" and "licensing-sidenav" match and "navy" does not) is dropped like <nav>.
# The words are navigation only: "banner", "header" and "sidebar" containers too often
# hold the document title, its effective date, or a carve-out.
FURNITURE_TAGS = {"div", "section", "ul", "ol"}
FURNITURE_WORDS = {"nav", "subnav", "navbar", "navigation", "sidenav", "breadcrumb", "breadcrumbs"}
# A name-based guess must never hide the document. If these drops would remove more than
# this share of the text, the guess is wrong for this page (a wrapper named "nav-layout"
# around everything) and none of them is applied.
FURNITURE_MAX_SHARE = 0.2
_WORD_SPLIT = re.compile(r"[-_\s]+")
_WS = re.compile(r"\s+")
# An href that points at a document to download and not at a page to read.
DOWNLOAD_HREF = re.compile(r"\.(?:pdf|docx?|rtf)(?:[?#]|$)")
_RULE = "---"
_EMPTY_HEADING = re.compile(r"^#{1,6}$")
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

# Invisible code points that CMS round-trips sprinkle into legal text and that
# carry no meaning: zero-width space/joiners, BOM, soft hyphen, word joiner.
INVISIBLE = re.compile("[​‌‍⁠﻿­]")
# Horizontal whitespace incl. NBSP and the Unicode space family.
HSPACE = re.compile("[ \t\r\f\v   -   　]+")

SELECTOR_RE = re.compile(r"^([a-zA-Z][\w-]*)?(?:#([\w-]+))?((?:\.[\w-]+)*)$")


class Selector:
    """A deliberately tiny selector: optional tag, optional #id, any .classes."""

    def __init__(self, text: str) -> None:
        m = SELECTOR_RE.match(text.strip())
        if not text.strip() or not m:
            raise ValueError(f"unsupported selector {text!r} (use tag, #id, .class, or tag#id.class)")
        self.text = text.strip()
        self.tag = (m.group(1) or "").lower() or None
        self.id = m.group(2)
        self.classes = {c for c in m.group(3).split(".") if c}

    def matches(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if self.tag and tag != self.tag:
            return False
        a = {k.lower(): (v or "") for k, v in attrs}
        if self.id is not None and a.get("id") != self.id:
            return False
        return not self.classes or self.classes <= set(a.get("class", "").split())


def _attr(attrs: list[tuple[str, str | None]], name: str) -> str:
    """The attribute's value, lowercased and stripped ("" when absent)."""
    return next(((v or "").strip().lower() for k, v in attrs if k.lower() == name), "")


class Extractor(HTMLParser):
    """Emits (in_region, text_fragment) pairs in document order.

    While a dropped element is open, everything inside it is buffered rather than
    thrown away. Its own end tag discards the buffer. If instead an element that
    was open before it closes first, or the input ends, the element was never
    closed: the buffer is replayed as ordinary content, so malformed markup can
    add text to a snapshot but can never silently remove the rest of the page.
    """

    def __init__(self, selector: Selector | None = None, *, furniture: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.selector = selector
        # Drop name-matched navigation containers (FURNITURE_WORDS). Never with a selector:
        # a person chose that element, and what is inside it is theirs to judge.
        self.furniture = furniture and selector is None
        self.heading_stack: list[str] = []
        self.region_depth = 0
        self.saw_region = False
        # Open-tag stack of region starts so arbitrary selected elements
        # (e.g. <div id=terms>) close correctly: each entry is True when that
        # open tag started a region.
        self.region_stack: list[tuple[str, bool]] = []
        self.out: list[tuple[bool, str]] = []
        # The dropped element being skipped, if any: the tags open inside it (root
        # first) and everything seen since its start tag.
        self.drop_stack: list[str] = []
        self.drop_events: list[tuple[str, Any, Any]] = []
        self.drop_root = ""
        self.drop_in_region = False
        # Text (in characters) discarded inside furniture that sits within the document
        # region, plus text lost to an unclosed DROP_SILENT element. Reported in the
        # meta sidecar: a large number means terms may be sitting where nobody is looking.
        self.dropped_region_chars = 0
        # One entry per kept link to a downloadable document (DOWNLOAD_HREF): was it inside the
        # document region? Many of them on a short page mean the terms are in the files, not here.
        self.download_links: list[bool] = []
        self.reopened = 0

    def _emit(self, s: str) -> None:
        self.out.append((self.region_depth > 0, s))

    def _is_region_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if self.selector is not None:
            return self.selector.matches(tag, attrs)
        return tag in MAIN_REGIONS or _attr(attrs, "role") == ROLE_REGION

    def _is_dropped(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in DROP_ALWAYS or (tag in DROP_CHROME and self.region_depth == 0):
            return True
        role = _attr(attrs, "role")
        if role in ROLE_DROP_ALWAYS or (role in ROLE_DROP_CHROME and self.region_depth == 0):
            return True
        if self.furniture and tag in FURNITURE_TAGS:
            names = f"{_attr(attrs, 'id')} {_attr(attrs, 'class')}".lower()
            return not FURNITURE_WORDS.isdisjoint(_WORD_SPLIT.split(names))
        return False

    def _dropped_text_chars(self) -> int:
        """Characters of prose in the buffered subtree (nested DROP_SILENT content excluded)."""
        silent, total = 0, 0
        for kind, tag, data in self.drop_events:
            if kind == "start" and tag in DROP_SILENT:
                silent += 1
            elif kind == "end" and tag in DROP_SILENT and silent:
                silent -= 1
            elif kind == "data" and not silent:
                total += len(" ".join(str(data).split()))
        return total

    def _end_drop(self, *, closed: bool) -> None:
        """Leave drop mode. `closed`: the element's own end tag arrived (discard), else replay."""
        root, events = self.drop_root, self.drop_events
        if closed:
            if self.drop_in_region and root not in DROP_SILENT:
                self.dropped_region_chars += self._dropped_text_chars()
            self.drop_stack, self.drop_events = [], []
            return
        if root in DROP_SILENT:
            if root not in DROP_RAW:  # unclosed <svg>, <noscript>…: what followed is lost, so count it
                self.dropped_region_chars += self._dropped_text_chars()
            self.drop_stack, self.drop_events = [], []
            return
        self.reopened += 1
        if self.reopened > MAX_REOPENED:
            raise ValueError(f"more than {MAX_REOPENED} unclosed elements")
        self.drop_stack, self.drop_events = [], []
        for kind, tag, data in events:
            if kind == "start":
                self.handle_starttag(tag, data)
            elif kind == "end":
                self.handle_endtag(tag)
            else:
                self.handle_data(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.drop_stack:
            self.drop_events.append(("start", tag, attrs))
            if tag not in VOID:
                self.drop_stack.append(tag)
            return
        if self._is_dropped(tag, attrs):
            self.drop_stack, self.drop_events = [tag], []
            self.drop_root = tag
            self.drop_in_region = self.region_depth > 0
            return
        starts_region = self._is_region_start(tag, attrs)
        if starts_region:
            self.region_depth += 1
            self.saw_region = True
        if tag == "a" and DOWNLOAD_HREF.search(_attr(attrs, "href")):
            self.download_links.append(self.region_depth > 0)
        if tag in HEADINGS:
            self._emit("\n\n" + "#" * HEADINGS[tag] + " ")
            self.heading_stack.append(tag)
        elif tag == "li":
            self._emit("\n- ")
        elif tag in ("br", "tr", "dt"):
            self._emit("\n")
        elif tag == "hr":
            self._emit("\n---\n")
        if tag not in VOID:
            self.region_stack.append((tag, starts_region))

    def handle_endtag(self, tag: str) -> None:
        while self.drop_stack:
            if tag in self.drop_stack:
                idx = len(self.drop_stack) - 1 - self.drop_stack[::-1].index(tag)
                del self.drop_stack[idx:]
                if self.drop_stack:
                    self.drop_events.append(("end", tag, None))
                else:
                    self._end_drop(closed=True)
                return
            if not any(open_tag == tag for open_tag, _ in self.region_stack):
                self.drop_events.append(("end", tag, None))  # a stray end tag: nothing it could close
                return
            # An element opened BEFORE the dropped one is closing: the dropped element was
            # never closed. Replay it as content, then let this end tag take effect.
            self._end_drop(closed=False)
        if tag in self.heading_stack:
            del self.heading_stack[self.heading_stack.index(tag) :]
        if tag in HEADINGS or tag == "tr":
            self._emit("\n")
        elif tag in ("td", "th"):
            self._emit(" | ")
        elif tag in BLOCK_END:
            self._emit("\n\n")
        # Pop to the matching open tag (tolerates unclosed inner elements).
        for i in range(len(self.region_stack) - 1, -1, -1):
            if self.region_stack[i][0] == tag:
                closed_regions = sum(1 for _, started in self.region_stack[i:] if started)
                self.region_depth = max(0, self.region_depth - closed_regions)
                del self.region_stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if self.drop_stack:
            self.drop_events.append(("data", None, data))
        elif self.heading_stack:
            # A heading is one line. Source line breaks inside it (<h2>\n  Title\n</h2>) would
            # otherwise leave a bare "##" with the title demoted to a paragraph below it.
            self._emit(_WS.sub(" ", data))
        else:
            self._emit(data)

    def close(self) -> None:
        super().close()
        while self.drop_stack:  # the input ended inside a dropped element
            self._end_drop(closed=False)


def tidy(text: str) -> str:
    """Whitespace canonicalization — the deterministic final form."""
    text = INVISIBLE.sub("", text)
    lines = []
    for raw_line in text.split("\n"):
        line = HSPACE.sub(" ", raw_line).strip()
        while line.endswith(" |"):  # trailing table-cell separators (a loop: the regex was quadratic)
            line = line[:-2]
        lines.append(line)
    out: list[str] = []
    last_text = ""  # the last non-blank line kept
    for line in lines:
        if _EMPTY_HEADING.match(line):
            continue  # a heading with no text (an icon, an image) says nothing
        if line == _RULE and last_text in ("", _RULE):
            continue  # a rule with nothing above it, or straight after another rule
        if line == "" and (not out or out[-1] == ""):
            continue
        out.append(line)
        last_text = line or last_text
    while out and out[-1] in ("", _RULE):  # ...and a rule with nothing below it
        out.pop()
    return "\n".join(out) + "\n"


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.I)


def sniff_charset(raw: bytes, declared: str | None = None) -> str:
    """Pick the decoder: BOM, then the caller's (HTTP) charset, then <meta>, else utf-8.

    Anything unknown to Python's codec registry falls back to utf-8 so the
    result is still deterministic.
    """
    for bom, name in ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            return name
    candidates = []
    if declared:
        candidates.append(declared)
    m = _META_CHARSET.search(raw[:8192])
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    for c in candidates:
        try:
            return codecs.lookup(c).name
        except LookupError:
            continue
    return "utf-8"


def extract_html(raw: bytes, selector: Selector | None = None, charset: str | None = None) -> tuple[str, int]:
    """(normalized text, characters of text dropped inside the document region)."""
    text = raw.decode(charset or sniff_charset(raw), errors="replace")

    def extract(*, furniture: bool) -> tuple[str, int]:
        p = Extractor(selector, furniture=furniture)
        p.feed(text)
        p.close()
        if selector is not None and not p.saw_region:
            raise LookupError(f"selector {selector.text!r} matched nothing")
        # Prefer region content when the page marks one; else whole body.
        fragments = [s for in_region, s in p.out if in_region] if p.saw_region else [s for _, s in p.out]
        return tidy("".join(fragments)), p.dropped_region_chars

    plain = extract(furniture=False)
    if selector is not None:
        return plain
    tight = extract(furniture=True)
    # The name-based drops are a guess; keep them only while they trim, not gut, the page.
    if len(tight[0].strip()) < (1 - FURNITURE_MAX_SHARE) * len(plain[0].strip()):
        return plain
    return tight


def count_download_links(raw: bytes, selector: Selector | None = None, charset: str | None = None) -> int:
    """Links to downloadable documents (PDF, Word) in the text that is kept.

    Counted, never followed. A page that is mostly such links is an index of files: the
    terms are in the downloads, and a change inside one of them does not show on the page.
    """
    p = Extractor(selector)
    p.feed(raw.decode(charset or sniff_charset(raw), errors="replace"))
    p.close()
    return sum(p.download_links) if p.saw_region else len(p.download_links)


def from_html(raw: bytes, selector: Selector | None = None, charset: str | None = None) -> str:
    return extract_html(raw, selector, charset)[0]


def pdf_version() -> str | None:
    try:
        import pypdf
    except ImportError:
        return None
    return getattr(pypdf, "__version__", "unknown")


def from_pdf(raw: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        sys.exit("normalize.py: PDF input requires pypdf — run: pip install pypdf")

    reader = PdfReader(io.BytesIO(raw))
    pages = [(page.extract_text() or "") for page in reader.pages]
    return tidy("\n\n".join(pages))


# A real page opens with one of these within its first few KB. Plain-text
# terms that merely *mention* a tag mid-sentence rarely do.
_HTML_MARKER = re.compile(rb"<(!doctype|html|head|body|main|article|section|div|p|h[1-6]|table|ul|ol)[\s>]")


def detect(raw: bytes) -> str:
    if raw[:5] == b"%PDF-":
        return "pdf"
    head = raw[:4096].lower()
    if _HTML_MARKER.search(head):
        return "html"
    return "text"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw_file")
    ap.add_argument("--format", choices=["html", "pdf", "text"], default=None)
    ap.add_argument("--select", default=None, help="HTML region selector: tag, #id, .class, tag#id.class")
    ap.add_argument("--charset", default=None, help="charset from the HTTP Content-Type header, if any")
    ap.add_argument("--meta", default=None, help="write a JSON sidecar describing the pipeline here")
    args = ap.parse_args()

    try:
        selector = Selector(args.select) if args.select else None
    except ValueError as e:
        sys.exit(f"normalize.py: {e}")

    with open(args.raw_file, "rb") as f:
        raw = f.read()
    fmt = args.format or detect(raw)
    charset: str | None = None
    extractor: str | None = None
    dropped: int | None = None
    downloads: int | None = None
    if fmt == "pdf":
        normalized = from_pdf(raw)
        extractor = f"pypdf {pdf_version()}"
    elif fmt == "html":
        charset = sniff_charset(raw, args.charset)
        try:
            normalized, dropped = extract_html(raw, selector, charset)
            downloads = count_download_links(raw, selector, charset)
        except LookupError as e:
            sys.exit(f"normalize.py: {e} in {args.raw_file} — page restructured? treat as a fetch failure")
        except ValueError as e:
            sys.exit(f"normalize.py: {e} in {args.raw_file} — markup too broken to read; treat as a fetch failure")
    else:
        charset = sniff_charset(raw, args.charset)
        normalized = tidy(raw.decode(charset, errors="replace"))
    if not normalized.strip():
        # An empty snapshot would hash stably and mask every later change.
        sys.exit(f"normalize.py: no text extracted from {args.raw_file} — treat as a fetch failure")

    if args.meta:
        meta = {
            "normalizer_version": NORMALIZER_VERSION,
            "source_format": fmt,
            "charset": charset,
            "selector": selector.text if selector else None,
            "extractor": extractor,
            "sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
            "raw_bytes": len(raw),
            # Text inside <aside>/<form>/<label>/… within the document region: dropped, so not hashed.
            "dropped_region_chars": dropped,
            # Links to PDF/Word files in the kept text: counted so check.py can say "this is an index page".
            "download_links": downloads,
        }
        with open(args.meta, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, sort_keys=True)
            f.write("\n")
    sys.stdout.write(normalized)


if __name__ == "__main__":
    main()
