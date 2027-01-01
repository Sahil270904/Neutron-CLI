"""Claude-CLI-style selectable terminal menu for permission prompts.

Renders a vertical list of options with a ``❯`` pointer, highlighted in an
accent colour. Navigation:

  * Up / Down arrows (or ``k`` / ``j``) move the pointer (wraps around)
  * Home / End jump to the first / last option
  * Enter confirms the highlighted option
  * Pressing a number (1-9) selects that option immediately
  * Esc cancels (returns ``None``)
  * Ctrl+C raises ``KeyboardInterrupt``

Only the standard library is used: ``msvcrt`` on Windows, ``termios`` on POSIX.
Rendering uses ``rich.live.Live`` (transient), so the menu is redrawn in place
and removed cleanly once a choice is made.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from rich.console import Console
from rich.live import Live
from rich.text import Text


@dataclass(frozen=True)
class MenuOption:
    """One selectable row in a permission menu."""

    label: str
    value: str
    hint: str | None = None


def is_interactive() -> bool:
    """True when both stdin and stdout are attached to a terminal."""
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, ValueError, OSError):
        return False


# --------------------------------------------------------------------------- #
# Raw key reading
# --------------------------------------------------------------------------- #
def _read_key_windows() -> str:
    import msvcrt
    import time

    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        # Special key: a second call returns the scan code.
        code = msvcrt.getwch()
        return {"H": "up", "P": "down", "G": "home", "O": "end"}.get(code, "ignore")
    if ch == "\x1b":
        # Some terminals (VT input mode / Windows Terminal) send ANSI escape
        # sequences: ESC [ A/B/H/F. Wait briefly for the rest to arrive.
        seq = ""
        deadline = time.perf_counter() + 0.05
        while time.perf_counter() < deadline:
            if msvcrt.kbhit():
                seq += msvcrt.getwch()
                if len(seq) >= 2:
                    break
            else:
                time.sleep(0.005)
        if seq[:1] in ("[", "O") and len(seq) >= 2:
            return {"A": "up", "B": "down", "H": "home", "F": "end"}.get(seq[-1], "ignore")
        return "escape"
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        return "interrupt"
    return ch.lower()


def _read_key_posix() -> str:
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = os.read(fd, 1).decode("utf-8", errors="ignore")
        if ch == "\x1b":
            seq = ""
            while select.select([fd], [], [], 0.02)[0]:
                seq += os.read(fd, 1).decode("utf-8", errors="ignore")
            if seq[:1] in ("[", "O") and seq:
                return {"A": "up", "B": "down", "H": "home", "F": "end"}.get(seq[-1], "ignore")
            return "escape"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    if ch in ("\r", "\n"):
        return "enter"
    if ch == "\x03":
        return "interrupt"
    return ch.lower()


def read_key() -> str:
    """Read one keypress and return a normalised token."""
    if os.name == "nt":
        return _read_key_windows()
    return _read_key_posix()


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def _render_menu(
    question: str,
    options: Sequence[MenuOption],
    selected: int,
    accent: str,
) -> Text:
    text = Text()
    text.append(f" {question}\n", style="bold")
    text.append("\n")
    for idx, option in enumerate(options, start=1):
        active = idx - 1 == selected
        if active:
            text.append(" ❯ ", style=f"bold {accent}")
            text.append(f"{idx}. ", style=f"bold {accent}")
            text.append(option.label, style=f"bold {accent}")
        else:
            text.append("   ", style="dim")
            text.append(f"{idx}. ", style="dim")
            text.append(option.label)
        if option.hint:
            text.append(f"  {option.hint}", style="dim")
        text.append("\n")
    text.append("\n ↑/↓ move · Enter select · 1-9 quick pick · Esc cancel", style="dim")
    return text


def select_option(
    options: Sequence[MenuOption],
    *,
    question: str = "Do you want to proceed?",
    console: Console | None = None,
    accent: str = "cyan",
    default_index: int = 0,
    key_reader: Callable[[], str] | None = None,
) -> str | None:
    """Show an interactive menu and return the chosen option's ``value``.

    Returns ``None`` if the user cancels with Esc. Raises ``KeyboardInterrupt``
    on Ctrl+C. ``key_reader`` is injectable for tests.
    """
    if not options:
        raise ValueError("select_option requires at least one option")
    console = console or Console()
    read = key_reader or read_key
    selected = max(0, min(default_index, len(options) - 1))

    with Live(
        _render_menu(question, options, selected, accent),
        console=console,
        auto_refresh=False,
        transient=True,
    ) as live:
        while True:
            try:
                key = read()
            except KeyboardInterrupt:
                raise
            if key == "interrupt":
                raise KeyboardInterrupt
            if key == "up" or key == "k":
                selected = (selected - 1) % len(options)
            elif key == "down" or key == "j":
                selected = (selected + 1) % len(options)
            elif key == "home":
                selected = 0
            elif key == "end":
                selected = len(options) - 1
            elif key == "enter":
                return options[selected].value
            elif key == "escape":
                return None
            elif key.isdigit() and 1 <= int(key) <= len(options):
                return options[int(key) - 1].value
            else:
                continue
            live.update(_render_menu(question, options, selected, accent), refresh=True)

        # unreachable
