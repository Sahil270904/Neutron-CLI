"""Browser Control toolset — stateful headless Chromium automation via Playwright."""

from app.tools.browser_control.actions import BrowserActionError, BrowserUnavailableError
from app.tools.browser_control.session import get_manager
from app.tools.browser_control.tool import (
    BROWSER_APPROVAL_TOOLS,
    BROWSER_TOOLS,
    browser_click,
    browser_close,
    browser_get_dom,
    browser_navigate,
    browser_screenshot,
    browser_scroll,
    browser_type,
)

__all__ = [
    "BROWSER_APPROVAL_TOOLS",
    "BROWSER_TOOLS",
    "BrowserActionError",
    "BrowserUnavailableError",
    "browser_click",
    "browser_close",
    "browser_get_dom",
    "browser_navigate",
    "browser_screenshot",
    "browser_scroll",
    "browser_type",
    "get_manager",
]
