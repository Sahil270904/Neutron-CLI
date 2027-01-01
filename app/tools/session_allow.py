"""In-memory, CLI-session-only allowlist for tool-level approvals.

Used by "allow for this session" choices that are not folder-scoped (e.g.
``browser_click`` / ``browser_type``). Strictly in memory: never written to
disk, never persisted in the LangGraph checkpoint, and cleared on /new and on
CLI exit. High-risk tools such as ``run_code`` and ``delete_path`` are never
covered by this list.
"""

from __future__ import annotations


class ToolSessionAllowlist:
    def __init__(self) -> None:
        self._tools: set[str] = set()

    def allow(self, tool_name: str) -> None:
        if tool_name:
            self._tools.add(tool_name)

    def is_allowed(self, tool_name: str) -> bool:
        return tool_name in self._tools

    def snapshot(self) -> list[str]:
        return sorted(self._tools)

    def clear(self) -> None:
        self._tools.clear()


TOOL_SESSION_ALLOWLIST = ToolSessionAllowlist()
