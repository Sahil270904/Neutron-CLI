"""HTML -> clean Markdown extraction and link discovery for web_fetch.

Uses ``trafilatura`` (Readability-style main-content extraction) when
available, with a BeautifulSoup fallback so the tool keeps working if the
optional dependency is missing. Script/style/noscript/svg boilerplate is
stripped in both paths, blank lines are collapsed and output is truncated
cleanly with an explicit notice.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import urljoin

logger = logging.getLogger(__name__)

try:  # optional but recommended
    import trafilatura  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    trafilatura = None  # type: ignore

try:
    from bs4 import BeautifulSoup  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    BeautifulSoup = None  # type: ignore

try:
    from markdownify import markdownify as _markdownify  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    _markdownify = None  # type: ignore

_STRIP_TAGS = ("script", "style", "noscript", "svg", "iframe", "template")
_LINKED_TAGS = ("nav", "footer", "header", "aside")
_BOILERPLATE_SELECTORS = (
    "[hidden]",
    "[aria-hidden='true']",
    "[style*='display:none']",
    "[style*='display: none']",
    "[style*='visibility:hidden']",
    "[style*='visibility: hidden']",
    ".cookie-banner",
    ".cookie-consent",
    ".cookie-notice",
    "#cookie-banner",
    "#cookie-consent",
)
_MULTI_BLANK = re.compile(r"\n{3,}")
_INLINE_WS = re.compile(r"[ \t]+")


@dataclass(slots=True)
class ParsedPage:
    title: str
    content_markdown: str
    links: list[dict[str, str]] = field(default_factory=list)
    extraction_method: str = "trafilatura"
    truncated: bool = False


def _clean_markdown(text: str) -> str:
    """Collapse excessive blank lines / trailing spaces without touching indentation."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MULTI_BLANK.sub("\n\n", text)
    lines = [line.rstrip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Slice to ``max_chars`` and append a clear truncation note when cut."""
    if max_chars < 1:
        max_chars = 1
    if len(text) <= max_chars:
        return text, False
    note = f"\n\n...[truncated at {max_chars} chars]"
    keep = max(0, max_chars - len(note))
    return text[:keep] + note, True


def _looks_like_html(text: str) -> bool:
    head = text.lstrip()[:2000].lower()
    return any(tag in head for tag in ("<!doctype html", "<html", "<body", "<article", "<div", "<p>", "<h1"))


def _extract_title_fallback(html: str) -> str:
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        og = soup.find("meta", attrs={"property": "og:title"})
        if og and og.get("content"):
            return str(og["content"]).strip()
        if soup.title and soup.title.string:
            return soup.title.string.strip()
        h1 = soup.find("h1")
        if h1:
            return " ".join(h1.get_text(" ", strip=True).split())
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    return unescape(match.group(1)).strip() if match else ""


def _extract_title_meta(html: str, url: str) -> str:
    meta = None
    if trafilatura is not None:
        try:
            meta = trafilatura.extract_metadata(html, default_url=url)
        except Exception:
            meta = None
    if meta is not None and getattr(meta, "title", None):
        return str(meta.title).strip()
    return _extract_title_fallback(html)


def _extract_links(html: str, base_url: str) -> list[dict[str, str]]:
    """Return a deduplicated list of http(s) links found in the page body."""
    soup = None
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(_STRIP_TAGS):
            tag.decompose()
        for tag in soup(_LINKED_TAGS):
            tag.decompose()
        containers = [soup]
    else:
        containers = []

    raw_links: list[tuple[str, str]] = []
    if containers:
        for a in containers[0].find_all("a", href=True):
            href = str(a["href"]).strip()
            text = " ".join(a.get_text(" ", strip=True).split())
            raw_links.append((text, href))
    else:
        for match in re.finditer(
            r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html, re.IGNORECASE | re.DOTALL
        ):
            href = match.group(1).strip()
            text = " ".join(unescape(re.sub(r"<[^>]+>", " ", match.group(2))).split())
            raw_links.append((text, href))

    seen: set[str] = set()
    links: list[dict[str, str]] = []
    for text, href in raw_links:
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href)
        if absolute.lower().startswith(("http://", "https://")) and absolute not in seen:
            seen.add(absolute)
            links.append({"text": text or absolute, "url": absolute})
    return links


def _fallback_markdown(html: str) -> str:
    if BeautifulSoup is None:
        return re.sub(r"<[^>]+>", " ", html)
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_STRIP_TAGS):
        tag.decompose()
    for tag in soup(_LINKED_TAGS):
        tag.decompose()
    for selector in _BOILERPLATE_SELECTORS:
        try:
            for tag in soup.select(selector):
                tag.decompose()
        except Exception:
            continue
    if _markdownify is not None:
        md = _markdownify(str(soup), heading_style="ATX")
    else:
        md = soup.get_text("\n")
    return _clean_markdown(unescape(md))


def parse_html(html: str, *, url: str, max_chars: int, extract_links: bool = False) -> ParsedPage:
    """Extract the main readable content from ``html`` as clean Markdown."""
    title = _extract_title_meta(html, url)
    markdown_text: str | None = None
    method = "trafilatura"

    if trafilatura is not None:
        try:
            markdown_text = trafilatura.extract(
                html,
                url=url,
                output_format="markdown",
                include_comments=False,
                include_tables=True,
                include_formatting=True,
                include_links=extract_links,
                deduplicate=True,
                favor_precision=False,
            )
        except Exception:
            logger.debug("trafilatura extraction failed; using fallback", exc_info=True)
            markdown_text = None
    if markdown_text is None:
        method = "fallback"
        markdown_text = _fallback_markdown(html)

    markdown_text = _clean_markdown(markdown_text or "")
    if not title:
        # Use the first markdown heading as the title when metadata is missing.
        for line in markdown_text.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    if not title:
        title = url

    content, truncated = truncate_text(markdown_text, max_chars)
    links = _extract_links(html, url) if extract_links else []
    return ParsedPage(
        title=title,
        content_markdown=content,
        links=links,
        extraction_method=method,
        truncated=truncated,
    )


def parse_plain_text(text: str, *, max_chars: int) -> tuple[str, bool]:
    return truncate_text(_clean_markdown(text), max_chars)


def parse_json_text(text: str, *, max_chars: int) -> tuple[str, bool]:
    """Pretty-print JSON into a fenced block when possible, then truncate."""
    try:
        obj = json.loads(text)
        pretty = json.dumps(obj, indent=2, ensure_ascii=False)
        return truncate_text(f"```json\n{pretty}\n```", max_chars)
    except Exception:
        return truncate_text(text.strip(), max_chars)
