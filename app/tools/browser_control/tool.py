"""Browser Control toolset: a stateful dedicated Chromium via Playwright.

Each tool is wrapped by the shared execution guardrail
(``app.tools.guardrails.guarded_tool``): it shows the tool name, resolved
arguments and risk tier (``browser_click``/``browser_type``/``browser_screenshot``
are ``SHELL``; navigation and read-only actions are ``LAUNCH``), prompts for
approval unless the LangGraph approval node already did, appends a JSON line to
the audit log, and returns ``{"ok", "data", "error", "truncated"}``.

`browser_navigate` starts a lazy browser session for the current conversation
(keyed by the LangGraph thread id) using a dedicated persistent profile under
``.neutron/browser_profile`` — never the user's main Brave profile. Headless
mode is controlled by ``NEUTRON_BROWSER_HEADLESS`` (default ``false`` so the
user can watch actions).
"""

from __future__ import annotations

import logging
from typing import Any

from app.config import get_settings
from app.tools import guardrails as g
from app.tools.browser_control import actions
from app.tools.browser_control.actions import BrowserActionError, BrowserUnavailableError
from app.tools.browser_control.session import get_manager, session_key_for_thread
from app.tools.schemas import (
    BrowserClickArgs,
    BrowserCloseArgs,
    BrowserGetDomArgs,
    BrowserNavigateArgs,
    BrowserScreenshotArgs,
    BrowserScrollArgs,
    BrowserTypeArgs,
)

logger = logging.getLogger(__name__)


def _pick(args: dict[str, Any], *keys: str) -> dict[str, Any]:
    """Resolved display arguments: only the keys the caller actually passed."""
    return {k: args[k] for k in keys if args.get(k) is not None}


def _run(fn: Any) -> g.ToolResult:
    """Run a browser operation and convert its payload/failures to a ToolResult."""
    try:
        payload = fn()
        if not payload.get("ok", True):
            return g.fail(str(payload.get("message") or "Browser action failed."), data=payload)
        data = {k: v for k, v in payload.items() if k != "ok"}
        truncated = bool(payload.get("truncated")) or "base64_data" in data
        return g.ok(data, truncated=truncated)
    except BrowserActionError as exc:
        return g.fail(f"{exc.error_type}: {exc.message}", data={"error_type": exc.error_type})
    except BrowserUnavailableError as exc:
        return g.fail(f"browser_unavailable: {exc}")
    except Exception as exc:  # defensive: never crash the agent
        logger.exception("Browser tool failed unexpectedly")
        return g.fail(f"browser_error: {exc}")


def _call(action: Any, *args: Any) -> dict[str, Any]:
    session = actions.require_session(session_key_for_thread())
    return session.call(action, *args)


@g.guarded_tool(tier=g.RiskTier.LAUNCH, schema=BrowserNavigateArgs,
               resolver=lambda a: _pick(a, "url", "wait_until"))
def browser_navigate(url: str, wait_until: str = "domcontentloaded") -> g.ToolResult:
    """Open a URL in the stateful Neutron Chromium browser and return a DOM snapshot.

    Use this for JavaScript-heavy sites, forms, and anything that needs clicks
    or typing. Local/private network addresses are blocked by default. Runs in a
    dedicated Playwright profile (never the main Brave profile). Returns JSON
    data: url, title, status_code, dom_snapshot (interactive elements with refs
    like n1, n2 ...).
    """
    settings = get_settings()

    def run() -> dict[str, Any]:
        # Validate before launching a browser so blocked URLs never start Chromium.
        actions._validate_browser_url(url)  # noqa: SLF001
        session = get_manager().get_or_create(session_key_for_thread())
        try:
            return session.call(
                actions.action_navigate, url, wait_until,
                timeout=max(30.0, settings.browser_nav_timeout_ms / 1000.0 + 20.0),
            )
        except BrowserActionError:
            raise
        except Exception as exc:
            if "closed" in str(exc).lower():
                raise BrowserActionError("no_active_page", "Browser session closed; retry browser_navigate.") from exc
            raise

    return _run(run)


@g.guarded_tool(tier=g.RiskTier.READ, schema=BrowserGetDomArgs, resolver=lambda a: _pick(a, "max_elements"))
def browser_get_dom(max_elements: int = 100) -> g.ToolResult:
    """Return a compact interactive snapshot of the currently open page.

    Lists visible interactive elements (links, buttons, inputs...) with a ref
    like 'n3', their role, label and selector, plus a short visible-text
    excerpt. Use the refs with browser_click / browser_type.
    """
    return _run(lambda: _call(actions.action_get_dom, max_elements))


@g.guarded_tool(tier=g.RiskTier.SHELL, schema=BrowserClickArgs, resolver=lambda a: _pick(a, "target"))
def browser_click(target: str) -> g.ToolResult:
    """Click an element on the open page.

    `target` may be a ref from browser_get_dom (e.g. 'n3'), a CSS selector, or
    the visible text of a button/link. Scrolls it into view, clicks, waits
    briefly for navigation, and returns a fresh DOM snapshot.
    """
    return _run(lambda: _call(actions.action_click, target))


@g.guarded_tool(tier=g.RiskTier.SHELL, schema=BrowserTypeArgs,
               resolver=lambda a: _pick(a, "target", "text", "clear_first", "submit"))
def browser_type(target: str, text: str, clear_first: bool = True, submit: bool = False) -> g.ToolResult:
    """Type text into an input/textarea/contenteditable on the open page.

    `target` may be a ref from browser_get_dom (e.g. 'n2'), a CSS selector, or
    the visible label/placeholder of the field. Optionally clears existing
    text first and presses Enter when `submit` is true.
    """
    return _run(lambda: _call(actions.action_type, target, text, clear_first, submit))


@g.guarded_tool(tier=g.RiskTier.LAUNCH, schema=BrowserScrollArgs,
               resolver=lambda a: _pick(a, "direction", "amount"))
def browser_scroll(direction: str, amount: int = 500) -> g.ToolResult:
    """Scroll the open page: direction is 'up', 'down', 'top', or 'bottom'.

    `amount` is the number of pixels for 'up'/'down' (default 500; ignored for
    'top'/'bottom'). Returns JSON with scroll_y, page_height, and at_bottom.
    """
    return _run(lambda: _call(actions.action_scroll, direction, amount))


@g.guarded_tool(tier=g.RiskTier.SHELL, schema=BrowserScreenshotArgs,
               resolver=lambda a: _pick(a, "full_page", "path"))
def browser_screenshot(full_page: bool = False, path: str | None = None) -> g.ToolResult:
    """Capture a PNG screenshot of the open page (viewport by default).

    If `path` is given, the PNG is saved to that file and data contains path,
    bytes, width and height. Otherwise data contains base64_data (image/png),
    width and height. Set full_page=true to capture the whole scrollable page.
    """
    return _run(lambda: _call(actions.action_screenshot, full_page, path))


@g.guarded_tool(tier=g.RiskTier.READ, schema=BrowserCloseArgs, resolver=lambda _a: {})
def browser_close() -> g.ToolResult:
    """Close the browser session for this conversation and free its memory.

    Safe to call even when no browser is open (idempotent).
    """
    def run() -> dict[str, Any]:
        closed = get_manager().close(session_key_for_thread())
        return {"ok": True, "closed": closed, "message": "Browser closed." if closed else "No browser was open."}

    return _run(run)


BROWSER_TOOLS = [
    browser_navigate,
    browser_get_dom,
    browser_click,
    browser_type,
    browser_scroll,
    browser_screenshot,
    browser_close,
]

# Tools whose calls pause for a dedicated graph approval payload (all browser
# actions are already guardrail-gated; browser_close is idempotent and read-only).
BROWSER_APPROVAL_TOOLS = frozenset({"browser_click", "browser_type"})
