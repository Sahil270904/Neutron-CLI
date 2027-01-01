"""Launch the Neutron Windows desktop app (pywebview + HTML frontend).

Run with:
    .venv\\Scripts\\pythonw.exe desktop\\main.py        (no console window)
    .venv\\Scripts\\python.exe desktop\\main.py --debug (webview dev tools)
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Make sure the project root (where .env lives) is the working directory even
# when the app is launched from a shortcut or a frozen executable.
os.environ.setdefault("NEUTRON_PROJECT_ROOT", str(_ROOT))


def _setup_logging() -> None:
    try:
        log_dir = _ROOT / ".neutron"
        log_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            filename=str(log_dir / "desktop.log"),
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
            encoding="utf-8",
        )
    except Exception:
        pass


def _apply_window_icon(title: str, icon_path: Path) -> None:
    """Give the Win32 window its own icon (pywebview's ``icon=`` is GTK/QT only)."""
    if sys.platform != "win32" or not icon_path.exists():
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        LR_LOADFROMFILE = 0x00000010
        LR_DEFAULTSIZE = 0x00000040
        IMAGE_ICON = 1
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        SM_CXICON, SM_CYICON = 11, 12
        SM_CXSMICON, SM_CYSMICON = 49, 50
        GCLP_HICON, GCLP_HICONSM = -14, -34

        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

        # Keep the HICON handles alive for the lifetime of the window.
        icons: list[int] = []
        cx_big, cy_big = user32.GetSystemMetrics(SM_CXICON), user32.GetSystemMetrics(SM_CYICON)
        cx_small, cy_small = user32.GetSystemMetrics(SM_CXSMICON), user32.GetSystemMetrics(SM_CYSMICON)
        for cx, cy in ((cx_big, cy_big), (cx_small, cy_small)):
            hicon = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
            if icon_path.suffix.lower() != ".ico" and not hicon:
                hicon = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if hicon:
                icons.append(hicon)
        if not icons:
            return
        hicon_big = icons[0]
        hicon_small = icons[1] if len(icons) > 1 else icons[0]

        pid = kernel32.GetCurrentProcessId()

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):
            owner = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value != pid or not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.strip() == title:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
                try:
                    set_class = user32.SetClassLongPtrW
                    set_class.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                    set_class.restype = ctypes.c_ssize_t
                    set_class(hwnd, GCLP_HICON, hicon_big)
                    set_class(hwnd, GCLP_HICONSM, hicon_small)
                except Exception:
                    pass
            return True

        user32.EnumWindows(_enum, 0)
    except Exception:
        logging.exception("Could not set the window icon")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    debug = "--debug" in argv or os.environ.get("NEUTRON_DESKTOP_DEBUG", "").strip() in ("1", "true", "yes")
    _setup_logging()

    import webview  # imported late so logging/root setup happens first

    from desktop.bridge import DesktopBridge

    bridge = DesktopBridge()
    web_dir = Path(__file__).resolve().parent / "web"
    index = web_dir / "index.html"
    if not index.exists():
        logging.error("Frontend assets missing: %s", index)
        return 1

    window = webview.create_window(
        "Neutron",
        url=index.as_uri(),
        js_api=bridge,
        width=1280,
        height=820,
        min_size=(880, 580),
        background_color="#0b0d13",
        text_select=True,
    )
    bridge._quit_callback = window.destroy

    icon_path = _ROOT / "assets" / "neutron.ico"

    def _on_shown() -> None:
        # WinForms may still be settling right after shown; apply now and once more shortly after.
        _apply_window_icon("Neutron", icon_path)

        def _late() -> None:
            time.sleep(0.4)
            _apply_window_icon("Neutron", icon_path)

        threading.Thread(target=_late, name="neutron-window-icon", daemon=True).start()

    try:
        window.events.shown += _on_shown
    except Exception:
        pass

    def _on_closed() -> None:
        try:
            bridge.shutdown()
        except Exception:
            logging.exception("Error during shutdown")

    window.events.closed += _on_closed

    storage = _ROOT / ".neutron" / "webview"
    try:
        storage.mkdir(parents=True, exist_ok=True)
    except Exception:
        storage = None

    try:
        webview.start(
            gui="edgechromium",
            debug=debug,
            private_mode=False,
            storage_path=str(storage) if storage else None,
        )
    except Exception:
        logging.exception("webview failed to start")
        raise
    finally:
        bridge.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
