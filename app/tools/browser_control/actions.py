"""Browser control actions: navigate, DOM snapshot, click, type, scroll, screenshot, close.

Each action receives the live :class:`BrowserSession` and runs on its worker
thread (see ``session.py``). Failures raise :class:`BrowserActionError` with a
stable ``error_type`` that the tool layer turns into a structured JSON error.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import Any

from app.config import get_settings
from app.tools.browser_control.dom import snapshot_dom
from app.tools.browser_control.session import (
    BrowserSession,
    BrowserUnavailableError,
    get_manager,
)
from app.tools.web_browsing.fetcher import FetchError, validate_url

logger = logging.getLogger(__name__)


class BrowserActionError(Exception):
    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


def _timeout_ms(action: bool = True) -> int:
    settings = get_settings()
    return int(settings.browser_action_timeout_ms if action else settings.browser_nav_timeout_ms)


def _validate_browser_url(url: str) -> None:
    """Apply the same SSRF guard as web_fetch; raises BrowserActionError."""
    try:
        validate_url(url, allow_local=get_settings().allow_local_network_fetch)
    except FetchError as exc:
        raise BrowserActionError(exc.error_type, exc.message) from exc


def _page_info(page: Any) -> dict[str, Any]:
    try:
        return {"url": page.url, "title": page.title()}
    except Exception:
        return {"url": getattr(page, "url", "") or "", "title": ""}


# --------------------------------------------------------------------------- #
# Target resolution (ref / CSS selector / visible text)
# --------------------------------------------------------------------------- #
def _locate(session: BrowserSession, target: str, *, for_typing: bool = False) -> Any:
    """Resolve ``target`` to a Playwright locator on the session's page."""
    page = session.page
    target = (target or "").strip()
    if not target:
        raise BrowserActionError("invalid_target", "Target must not be empty.")

    # 1) Snapshot ref like "n3" or already-expanded "[data-neutron-id='n3']"
    if target.startswith("[data-neutron-id="):
        loc = page.locator(target).first
        if loc.count() > 0:
            return loc
    elif len(target) >= 2 and target[0] in ("n", "N") and target[1:].isdigit():
        ref = "n" + target[1:]
        loc = page.locator(f"[data-neutron-id='{ref}']").first
        if loc.count() > 0:
            return loc
        # Ref not on the page (stale snapshot): fall through to selector/text.

    # 2) CSS selector (Playwright supports text=... and role=... syntax too)
    try:
        loc = page.locator(target).first
        if loc.count() > 0:
            return loc
    except Exception:
        pass

    # 3) Visible text (button / link / label / placeholder)
    candidates = (
        lambda: page.get_by_role("button", name=target, exact=False),
        lambda: page.get_by_role("link", name=target, exact=False),
        lambda: page.get_by_text(target, exact=False),
    ) if not for_typing else (
        lambda: page.get_by_label(target, exact=False),
        lambda: page.get_by_placeholder(target, exact=False),
        lambda: page.get_by_text(target, exact=False),
    )
    for factory in candidates:
        try:
            loc = factory().first
            if loc.count() > 0:
                return loc
        except Exception:
            continue

    kind = "input element" if for_typing else "clickable element"
    raise BrowserActionError(
        "target_not_found",
        f"Could not find {kind} matching {target!r}. Call browser_get_dom to see available refs and labels.",
    )


def _settle(page: Any, ms: int = 300) -> None:
    """Briefly wait for network/rendering to settle after an action."""
    try:
        page.wait_for_load_state("domcontentloaded", timeout=min(ms * 5, 5000))
    except Exception:
        pass
    try:
        page.wait_for_timeout(ms)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Actions (run on the session worker thread)
# --------------------------------------------------------------------------- #
def action_navigate(session: BrowserSession, url: str, wait_until: str = "domcontentloaded") -> dict[str, Any]:
    page = session.page
    _validate_browser_url(url)
    timeout = _timeout_ms(action=False)
    try:
        response = page.goto(url, wait_until=wait_until, timeout=timeout)
    except Exception as exc:
        message = str(exc)
        if "Timeout" in message or "timeout" in message.lower():
            raise BrowserActionError("timeout", f"Navigation to {url} timed out after {timeout}ms.") from exc
        if "net::ERR_NAME_NOT_RESOLVED" in message:
            raise BrowserActionError("network_error", f"Could not resolve host for {url}.") from exc
        raise BrowserActionError("navigation_error", f"Navigation to {url} failed: {message}") from exc
    _settle(page, 250)
    info = _page_info(page)
    snapshot = snapshot_dom(page, 100)
    status = None
    if response is not None:
        try:
            status = response.status
        except Exception:
            status = None
    return {
        "ok": True,
        "url": info["url"] or url,
        "title": info["title"],
        "status_code": status,
        "dom_snapshot": snapshot,
    }


def action_get_dom(session: BrowserSession, max_elements: int = 100) -> dict[str, Any]:
    return snapshot_dom(session.page, max_elements)


def action_click(session: BrowserSession, target: str) -> dict[str, Any]:
    page = session.page
    locator = _locate(session, target)
    timeout = _timeout_ms()
    try:
        locator.scroll_into_view_if_needed(timeout=timeout)
        locator.click(timeout=timeout)
    except Exception as exc:
        message = str(exc)
        if "Timeout" in message or "timeout" in message.lower():
            raise BrowserActionError(
                "timeout", f"Clicking {target!r} timed out after {timeout}ms (element may be covered or disabled)."
            ) from exc
        raise BrowserActionError("action_failed", f"Could not click {target!r}: {message}") from exc
    _settle(page, 300)
    info = _page_info(page)
    snapshot = snapshot_dom(page, 100)
    return {"ok": True, "url": info["url"], "title": info["title"], "dom_snapshot": snapshot}


def action_type(
    session: BrowserSession,
    target: str,
    text: str,
    clear_first: bool = True,
    submit: bool = False,
) -> dict[str, Any]:
    page = session.page
    locator = _locate(session, target, for_typing=True)
    timeout = _timeout_ms()
    try:
        locator.scroll_into_view_if_needed(timeout=timeout)
        if clear_first:
            try:
                locator.fill(text, timeout=timeout)
            except Exception:
                # Non-fillable elements (contenteditable, custom widgets): click + select all + type.
                locator.click(timeout=timeout)
                try:
                    locator.press("Control+A")
                except Exception:
                    pass
                locator.type(text, timeout=timeout)
        else:
            try:
                locator.click(timeout=timeout)
            except Exception:
                pass
            locator.type(text, timeout=timeout)
        if submit:
            try:
                locator.press("Enter", timeout=timeout)
            except Exception:
                page.keyboard.press("Enter")
    except Exception as exc:
        message = str(exc)
        if "Timeout" in message or "timeout" in message.lower():
            raise BrowserActionError("timeout", f"Typing into {target!r} timed out after {timeout}ms.") from exc
        raise BrowserActionError("action_failed", f"Could not type into {target!r}: {message}") from exc
    _settle(page, 300)
    info = _page_info(page)
    return {"ok": True, "url": info["url"], "title": info["title"]}


_SCROLL_READ_JS = r"""
() => {
  const doc = document.documentElement;
  const scrollY = window.scrollY || doc.scrollTop || document.body.scrollTop || 0;
  const pageHeight = Math.max(doc.scrollHeight, document.body.scrollHeight);
  const viewport = window.innerHeight || doc.clientHeight;
  return { scrollY: Math.round(scrollY), page_height: Math.round(pageHeight), viewport_height: Math.round(viewport),
           at_bottom: scrollY + viewport >= pageHeight - 2 };
}
"""


def action_scroll(session: BrowserSession, direction: str, amount: int = 500) -> dict[str, Any]:
    page = session.page
    direction = (direction or "").lower()
    if direction not in ("up", "down", "top", "bottom"):
        raise BrowserActionError("invalid_argument", "direction must be one of: up, down, top, bottom.")
    try:
        # "Smooth" scrolling, then wait for it to finish.
        page.evaluate(
            """
            ({direction, amount}) => {
              if (direction === 'top') window.scrollTo({top: 0, behavior: 'smooth'});
              else if (direction === 'bottom') window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'smooth'});
              else if (direction === 'up') window.scrollBy({top: -Math.abs(amount), behavior: 'smooth'});
              else window.scrollBy({top: Math.abs(amount), behavior: 'smooth'});
            }
            """,
            {"direction": direction, "amount": int(amount)},
        )
        page.wait_for_timeout(150)
        # Smooth scrolling is animated: wait until scrollY stops changing (max ~1.5s).
        previous = None
        for _ in range(15):
            current = page.evaluate(_SCROLL_READ_JS)
            if previous is not None and current.get("scrollY") == previous:
                break
            previous = current.get("scrollY")
            page.wait_for_timeout(100)
        data = page.evaluate(_SCROLL_READ_JS)
    except Exception as exc:
        raise BrowserActionError("action_failed", f"Scroll failed: {exc}") from exc
    return {
        "ok": True,
        "scroll_y": data.get("scrollY", 0),
        "page_height": data.get("page_height", 0),
        "at_bottom": bool(data.get("at_bottom")),
    }


def action_screenshot(
    session: BrowserSession, full_page: bool = False, path: str | None = None
) -> dict[str, Any]:
    page = session.page
    try:
        png = page.screenshot(type="png", full_page=bool(full_page))
    except Exception as exc:
        raise BrowserActionError("action_failed", f"Screenshot failed: {exc}") from exc
    width, height = 0, 0
    try:
        from PIL import Image  # type: ignore
        import io

        with Image.open(io.BytesIO(png)) as img:
            width, height = img.size
    except Exception:
        pass
    common: dict[str, Any] = {
        "ok": True,
        "mime_type": "image/png",
        "width": width,
        "height": height,
        "full_page": bool(full_page),
    }
    if path:
        from pathlib import Path

        from app.tools.fs_permissions import resolve_path

        try:
            target = resolve_path(path)
        except Exception as exc:
            raise BrowserActionError("invalid_argument", f"Invalid screenshot path: {exc}") from exc
        if target.is_dir():
            raise BrowserActionError("invalid_argument", f"Screenshot path is a folder: {target}")
        try:
            target.write_bytes(png)
        except OSError as exc:
            raise BrowserActionError("action_failed", f"Could not save screenshot to {target}: {exc}") from exc
        common["path"] = str(target)
        common["bytes"] = len(png)
        return common
    common["base64_data"] = base64.b64encode(png).decode("ascii")
    return common


def action_close(session: BrowserSession) -> dict[str, Any]:
    # The manager closes the session (and its worker thread) from the caller side.
    return {"ok": True, "closed": True}


# --------------------------------------------------------------------------- #
# Convenience wrappers used by the LangChain tools
# --------------------------------------------------------------------------- #
def require_session(session_key: str) -> BrowserSession:
    session = get_manager().get(session_key)
    if session is None:
        raise BrowserActionError(
            "no_active_page",
            "No browser page is open. Call browser_navigate first.",
        )
    return session


def run_action(session_key: str, fn: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """Run ``fn(session, *args, **kwargs)`` on the session worker thread."""
    session = require_session(session_key)
    return session.call(fn, *args, **kwargs)


def close_session(session_key: str) -> bool:
    return get_manager().close(session_key)


def open_session(session_key: str, timeout: float = 90.0) -> BrowserSession:
    """Ensure a session exists (lazy launch on first browser_* call)."""
    return get_manager().get_or_create(session_key)


__all__ = [
    "BrowserActionError",
    "BrowserUnavailableError",
    "action_click",
    "action_close",
    "action_get_dom",
    "action_navigate",
    "action_screenshot",
    "action_scroll",
    "action_type",
    "close_session",
    "open_session",
    "require_session",
    "run_action",
]

_ = time  # keep import explicit for future timing hooks
