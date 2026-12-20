"""Neutron wordmark: block-letter ASCII branding for the CLI welcome banner.

The wordmark is plain Unicode block characters (no images), styled with a
left-to-right gradient of the Neutron brand orange.
"""

from __future__ import annotations

from rich.text import Text

WORDMARK = (
    "█▄ █ █▀▀ █ █ ▀█▀ █▀▄ █▀█ █▄ █",
    "█ ▀█ █▀▀ █ █  █  █▀▄ █ █ █ ▀█",
    "▀  ▀ ▀▀▀ ▀▀▀  ▀  ▀ ▀ ▀▀▀ ▀  ▀",
)

# Brand orange gradient, left -> right (matches the Neutron logo palette)
_START = (242, 134, 92)  # #f2865c
_END = (255, 208, 172)  # #ffd0ac


def _lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def render_wordmark() -> Text:
    """Return the NEUTRON wordmark as Rich ``Text`` with a left-to-right orange gradient."""
    width = max(len(line) for line in WORDMARK)
    columns = [_lerp(_START, _END, c / max(width - 1, 1)) for c in range(width)]

    text = Text()
    for r, line in enumerate(WORDMARK):
        for c, ch in enumerate(line):
            if ch == " ":
                text.append(" ")
            else:
                col = columns[c]
                text.append(ch, style=f"#{col[0]:02x}{col[1]:02x}{col[2]:02x}")
        if r < len(WORDMARK) - 1:
            text.append("\n")
    return text
