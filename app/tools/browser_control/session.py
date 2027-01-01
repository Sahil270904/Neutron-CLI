"""Lazy singleton Playwright browser session manager.

One Chromium browser context is kept per Neutron conversation/session (keyed
by the LangGraph ``thread_id``). Nothing is started until the first
``browser_*`` tool call, so Neutron's startup time is unaffected. Sessions
idle longer than ``BROWSER_IDLE_TTL_SEC`` are closed by a small daemon sweep
thread and all sessions are closed on process exit.

Playwright's sync API is thread-affine, so each session owns a dedicated
worker thread that starts Playwright and runs every page action. Callers on
any thread (CLI main thread, FastAPI thread-pool workers, tests) submit work
through :meth:`BrowserSession.call`, which makes the session safe to share.
"""

from __future__ import annotations

import atexit
import logging
import queue
import threading
import time
from contextvars import ContextVar
from typing import Any, Callable, TypeVar

from app.config import get_settings

logger = logging.getLogger(__name__)

VIEWPORT = {"width": 1280, "height": 800}
DEFAULT_SESSION_KEY = "default"

_PLAYWRIGHT_INSTALL_HINT = (
    "Playwright Chromium is not available. Install it once with: "
    ".venv\\Scripts\\python.exe -m playwright install chromium"
)

T = TypeVar("T")

# The LangGraph thread id for the tool call currently executing (set by the registry).
_CURRENT_THREAD_ID: ContextVar[str | None] = ContextVar("neutron_thread_id", default=None)


def set_current_thread_id(thread_id: str | None) -> None:
    _CURRENT_THREAD_ID.set(thread_id)


def current_thread_id() -> str | None:
    return _CURRENT_THREAD_ID.get()


def session_key_for_thread(thread_id: str | None = None) -> str:
    """Map a LangGraph thread id to a browser session key."""
    tid = thread_id if thread_id is not None else current_thread_id()
    return str(tid) if tid else DEFAULT_SESSION_KEY


class BrowserUnavailableError(RuntimeError):
    """Raised when Playwright/Chromium cannot be started."""


class BrowserSession:
    """A browser context + page living on its own worker thread."""

    def __init__(self, session_key: str) -> None:
        self.session_key = session_key
        self.last_activity_at: float = time.monotonic()
        self._queue: queue.Queue[tuple[Callable[..., Any] | None, tuple[Any, ...], dict[str, Any], dict[str, Any]] | None] = queue.Queue()
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, name=f"neutron-browser-{session_key}", daemon=True
        )
        self._ready = threading.Event()
        self._thread.start()
        if not self._ready.wait(timeout=90):
            raise BrowserUnavailableError("Timed out while starting Chromium.")
        if self.playwright is None:  # launch failed; the start error was captured
            raise self._start_error or BrowserUnavailableError("Chromium failed to start.")

    # -- worker thread -------------------------------------------------------
    def _profile_dir(self) -> "str":
        """Per-session subfolder inside Neutron's dedicated browser profile."""
        import re as _re

        safe = _re.sub(r"[^A-Za-z0-9_.-]+", "_", self.session_key)[:60] or DEFAULT_SESSION_KEY
        profile = get_settings().browser_profile_path / safe
        profile.mkdir(parents=True, exist_ok=True)
        return str(profile)

    def _run(self) -> None:
        settings = get_settings()
        headless = bool(settings.neutron_browser_headless)
        self.playwright: Any = None
        self.browser: Any = None
        self.context: Any = None
        self.page: Any = None
        self._start_error: BaseException | None = None
        try:
            from playwright.sync_api import sync_playwright  # type: ignore

            self.playwright = sync_playwright().start()
            # Dedicated persistent Chromium profile under .neutron/browser_profile,
            # completely separate from the user's main Brave profile.
            self.context = self.playwright.chromium.launch_persistent_context(
                user_data_dir=self._profile_dir(),
                headless=headless,
                viewport=VIEWPORT,
                accept_downloads=False,
                ignore_https_errors=False,
            )
            self.browser = self.context.browser
            self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.set_default_timeout(int(settings.browser_action_timeout_ms))
            self.page.set_default_navigation_timeout(int(settings.browser_nav_timeout_ms))
            # Downloads are blocked by default.
            self.page.on("download", lambda download: download.cancel())
            logger.info("Started Chromium session %r (headless=%s)", self.session_key, headless)
        except BaseException as exc:  # noqa: BLE001 - forwarded to the caller
            message = str(exc)
            if "Executable doesn't exist" in message or "playwright install" in message.lower():
                self._start_error = BrowserUnavailableError(_PLAYWRIGHT_INSTALL_HINT)
            elif isinstance(exc, BrowserUnavailableError):
                self._start_error = exc
            else:
                self._start_error = BrowserUnavailableError(f"Could not start Chromium: {exc}")
            self._cleanup()
            self._ready.set()
            return

        self._ready.set()

        while True:
            item = self._queue.get()
            if item is None:
                break
            fn, args, kwargs, box = item
            try:
                box["result"] = fn(self, *args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised on the caller thread
                box["error"] = exc
            finally:
                box["done"].set()
        self._cleanup()

    def _cleanup(self) -> None:
        # With launch_persistent_context, closing the context closes the browser.
        for obj in (self.page, self.context, self.browser):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    logger.debug("Error closing browser resource", exc_info=True)
        self.page = self.context = self.browser = None
        if self.playwright is not None:
            try:
                self.playwright.stop()
            except Exception:
                logger.debug("Error stopping Playwright", exc_info=True)
            self.playwright = None

    # -- public API ----------------------------------------------------------
    def touch(self) -> None:
        self.last_activity_at = time.monotonic()

    def call(self, fn: Callable[..., T], *args: Any, timeout: float = 90.0, **kwargs: Any) -> T:
        """Run ``fn(session, *args, **kwargs)`` on the worker thread and return its result."""
        if self._closed or not self._thread.is_alive():
            raise BrowserUnavailableError("The browser session is closed. Call browser_navigate to start a new one.")
        box: dict[str, Any] = {"done": threading.Event()}
        self._queue.put((fn, args, kwargs, box))
        if not box["done"].wait(timeout=timeout):
            raise BrowserUnavailableError(f"Browser action timed out after {timeout:g}s.")
        self.touch()
        if "error" in box:
            raise box["error"]
        return box["result"]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._thread.join(timeout=15)
        if self._thread.is_alive():
            logger.warning("Browser worker for %r did not stop in time", self.session_key)


class BrowserSessionManager:
    """Thread-safe registry of browser sessions keyed by conversation id."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, BrowserSession] = {}
        self._sweeper: threading.Thread | None = None
        self._stop = threading.Event()

    def _start_sweeper(self) -> None:
        if self._sweeper is not None and self._sweeper.is_alive():
            return
        self._stop.clear()
        self._sweeper = threading.Thread(target=self._sweep_loop, name="neutron-browser-sweeper", daemon=True)
        self._sweeper.start()

    def _sweep_loop(self) -> None:
        while not self._stop.wait(15):
            try:
                self.close_idle()
            except Exception:  # pragma: no cover - sweeper must never die
                logger.exception("Browser idle sweep failed")

    def _ttl(self) -> int:
        return max(1, int(get_settings().browser_idle_ttl_sec))

    def close_idle(self, now: float | None = None) -> int:
        """Close sessions idle for longer than the configured TTL. Returns count closed."""
        ttl = self._ttl()
        now = time.monotonic() if now is None else now
        with self._lock:
            stale = [(k, s) for k, s in self._sessions.items() if now - s.last_activity_at > ttl]
            for key, session in stale:
                self._sessions.pop(key, None)
                session.close()
        if stale:
            logger.info("Closed %d idle browser session(s)", len(stale))
        return len(stale)

    def get(self, session_key: str = DEFAULT_SESSION_KEY) -> BrowserSession | None:
        with self._lock:
            self.close_idle()
            return self._sessions.get(session_key or DEFAULT_SESSION_KEY)

    def get_or_create(self, session_key: str = DEFAULT_SESSION_KEY) -> BrowserSession:
        key = session_key or DEFAULT_SESSION_KEY
        with self._lock:
            self.close_idle()
            existing = self._sessions.get(key)
            if existing is not None and existing._thread.is_alive():  # noqa: SLF001
                existing.touch()
                return existing
            self._sessions.pop(key, None)
            session = BrowserSession(key)
            self._sessions[key] = session
            self._start_sweeper()
            return session

    def close(self, session_key: str = DEFAULT_SESSION_KEY) -> bool:
        key = session_key or DEFAULT_SESSION_KEY
        with self._lock:
            session = self._sessions.pop(key, None)
        if session is None:
            return False
        session.close()
        return True

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()

    def shutdown(self) -> None:
        self._stop.set()
        self.close_all()

    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)


_MANAGER = BrowserSessionManager()
atexit.register(_MANAGER.shutdown)


def get_manager() -> BrowserSessionManager:
    return _MANAGER


__all__ = [
    "BrowserSession",
    "BrowserSessionManager",
    "BrowserUnavailableError",
    "DEFAULT_SESSION_KEY",
    "VIEWPORT",
    "current_thread_id",
    "get_manager",
    "session_key_for_thread",
    "set_current_thread_id",
]
