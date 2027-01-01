"""Web Browsing toolset: ``web_fetch`` (HTTP fetch + clean Markdown).

Wrapped by the shared execution guardrail (``READ`` tier): the approval prompt
shows the exact URL, every call is appended to the audit log and the return
value uses the standard envelope ``{"ok", "data", "error", "truncated"}``.
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.tools import guardrails as g
from app.tools.schemas import WebFetchArgs
from app.tools.web_browsing.fetcher import FetchError, fetch_url
from app.tools.web_browsing.parser import parse_html, parse_json_text, parse_plain_text

logger = logging.getLogger(__name__)

# Hard cap on the returned Markdown so a single page cannot flood the context.
MAX_OUTPUT_CHARS = 20_000


def _resolve_fetch(args: dict[str, Any]) -> dict[str, Any]:
    keys = ("url", "extract_links", "max_chars")
    return {k: args[k] for k in keys if args.get(k) not in (None, False, "")}


@g.guarded_tool(tier=g.RiskTier.READ, schema=WebFetchArgs, resolver=_resolve_fetch)
def web_fetch(url: str, extract_links: bool = False, max_chars: int | None = None) -> g.ToolResult:
    """Fetch a web page over HTTP/HTTPS and return its main content as clean Markdown.

    Use this to read articles, documentation, or any static web page. Local and
    private network addresses (localhost, 127.0.0.1, ::1, RFC1918) are blocked.
    Set extract_links=true to also get a deduplicated list of links found in the
    page. Output is capped at 20,000 characters and flagged with truncated=true
    when cut off. Returns JSON data: url, final_url, status_code, title,
    content_markdown, links (or error_type/message on failure).
    """
    settings = get_settings()
    requested = max_chars if max_chars is not None else settings.web_fetch_max_chars
    limit = max(1, min(int(requested), MAX_OUTPUT_CHARS))

    try:
        result = fetch_url(
            url,
            allow_local=settings.allow_local_network_fetch,
            timeout_sec=float(settings.web_fetch_timeout_sec),
            max_bytes=int(settings.web_fetch_max_bytes),
        )
        if result.content_type in ("text/html", "application/xhtml+xml"):
            page = parse_html(result.text, url=result.final_url, max_chars=limit, extract_links=extract_links)
            title, content, truncated, links = page.title, page.content_markdown, page.truncated, page.links
        elif result.content_type == "application/json":
            content, truncated = parse_json_text(result.text, max_chars=limit)
            title, links = "", []
        else:  # text/plain
            content, truncated = parse_plain_text(result.text, max_chars=limit)
            title, links = "", []
    except FetchError as exc:
        return g.fail(f"{exc.error_type}: {exc.message}",
                      data={"error_type": exc.error_type, "status_code": exc.status_code})
    except Exception as exc:  # defensive: never crash the agent
        logger.exception("web_fetch failed unexpectedly")
        return g.fail(f"network_error: {exc}")

    data = {
        "url": url,
        "final_url": result.final_url,
        "status_code": result.status_code,
        "title": title,
        "content_markdown": content,
        "links": links if extract_links else [],
    }
    return g.ok(data, truncated=bool(truncated))
