"""Shared execution guardrail + audit middleware for system/shell/web tools.

Every tool built with :func:`guarded_tool` runs through :func:`execute_guarded`:

  1. **Policy precheck** — optional hard block (e.g. ``format``/``diskpart``) that
     is never prompted.
  2. **Approval (HITL).** The exact tool name, resolved arguments and risk tier
     (``READ`` / ``LAUNCH`` / ``SHELL`` / ``DESTRUCTIVE``) are shown and the user
     is asked to confirm (``[y/N]``, default ``N``); ``DESTRUCTIVE`` requires
     typing ``YES``. Inside the LangGraph agent the approval node in
     ``app/agent/graph.py`` collects the decision via ``interrupt()`` first and
     calls the tool inside :func:`preapproved`, so the user is prompted exactly
     once. Direct calls fall back to the CLI prompt here.
  3. **Execution** with structured error capture.
  4. **Audit.** One JSON line is appended to ``logs/neutron_audit.jsonl`` (or
     ``NEUTRON_AUDIT_LOG_PATH``) with timestamp, tool_name, args, risk_tier,
     decision, status, duration_ms and output_preview (<= 500 chars).
  5. **Return format** (JSON string):
     ``{"ok": bool, "data": ..., "error": str | None, "truncated": bool}``
"""

from __future__ import annotations

import functools
import json
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel

from app.config import get_settings

logger = logging.getLogger(__name__)

OUTPUT_PREVIEW_CHARS = 500
DESTRUCTIVE_CONFIRM_WORD = "YES"

_PREAPPROVED: ContextVar[bool] = ContextVar("neutron_guardrail_preapproved", default=False)
_AUDIT_LOCK = threading.Lock()


class RiskTier(StrEnum):
    READ = "READ"
    LAUNCH = "LAUNCH"
    SHELL = "SHELL"
    DESTRUCTIVE = "DESTRUCTIVE"


@dataclass(slots=True)
class ToolResult:
    """Normalised tool result; serialised to the shared guardrail envelope."""

    ok: bool
    data: Any = None
    error: str | None = None
    truncated: bool = False
    timed_out: bool = False

    def to_json(self) -> str:
        return json.dumps(
            {"ok": bool(self.ok), "data": self.data, "error": self.error, "truncated": bool(self.truncated)},
            ensure_ascii=False,
            default=str,
        )


class ToolTimeout(Exception):
    """Raise from a guarded tool handler when an operation times out."""


def ok(data: Any = None, *, truncated: bool = False) -> ToolResult:
    return ToolResult(ok=True, data=data, truncated=truncated)


def fail(error: str, *, data: Any = None, timed_out: bool = False, truncated: bool = False) -> ToolResult:
    return ToolResult(ok=False, data=data, error=str(error), truncated=truncated, timed_out=timed_out)


# --------------------------------------------------------------------------- #
# Pre-approval hand-off from the LangGraph approval node
# --------------------------------------------------------------------------- #
@contextmanager
def preapproved() -> Iterator[None]:
    """Mark the current (single) guarded tool call as already approved by the user."""
    token = _PREAPPROVED.set(True)
    try:
        yield
    finally:
        _PREAPPROVED.reset(token)


def is_preapproved() -> bool:
    return _PREAPPROVED.get()


# --------------------------------------------------------------------------- #
# Registry of guarded tools
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class GuardedToolSpec:
    name: str
    tier: RiskTier
    resolver: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    tier_resolver: Callable[[dict[str, Any]], RiskTier | str] | None = None
    precheck: Callable[[dict[str, Any]], str | None] | None = None

    def resolve(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.resolver is None:
            return dict(args)
        try:
            resolved = self.resolver(dict(args))
            return resolved if isinstance(resolved, dict) else dict(args)
        except Exception as exc:  # display must never break the call
            logger.debug("Resolver for %s failed: %s", self.name, exc)
            return dict(args)

    def tier_for(self, args: dict[str, Any]) -> RiskTier:
        if self.tier_resolver is None:
            return self.tier
        try:
            return RiskTier(self.tier_resolver(dict(args)))
        except Exception:
            return self.tier

    def block_reason(self, args: dict[str, Any]) -> str | None:
        if self.precheck is None:
            return None
        try:
            return self.precheck(dict(args))
        except Exception as exc:
            return f"Blocked: could not validate arguments ({exc})."


_REGISTRY: dict[str, GuardedToolSpec] = {}


def is_guarded_tool(name: str | None) -> bool:
    return bool(name) and name in _REGISTRY


def tier_for(tool_name: str, args: dict[str, Any] | None = None) -> RiskTier:
    spec = _REGISTRY.get(tool_name)
    return spec.tier_for(args or {}) if spec is not None else RiskTier.READ


def resolve_args(tool_name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = _REGISTRY.get(tool_name)
    return spec.resolve(args or {}) if spec is not None else dict(args or {})


def requires_typed_yes(tool_name: str, args: dict[str, Any] | None = None) -> bool:
    return tier_for(tool_name, args or {}) is RiskTier.DESTRUCTIVE


def block_reason_for(tool_name: str, args: dict[str, Any] | None = None) -> str | None:
    spec = _REGISTRY.get(tool_name)
    return spec.block_reason(args or {}) if spec is not None else None


# --------------------------------------------------------------------------- #
# Audit log (JSONL)
# --------------------------------------------------------------------------- #
def append_audit(entry: dict[str, Any]) -> None:
    """Append one JSON line to the audit log. Never raises."""
    try:
        path = get_settings().audit_log_file
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with _AUDIT_LOCK, path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:  # pragma: no cover - audit must never break a tool call
        logger.exception("Failed to append guardrail audit entry")


def _audit(tool_name: str, args: dict[str, Any], tier: RiskTier, decision: str, status: str,
           duration_ms: int, output: str) -> None:
    append_audit(
        {
            "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "tool_name": tool_name,
            "args": args,
            "risk_tier": tier.value,
            "decision": decision,
            "status": status,
            "duration_ms": duration_ms,
            "output_preview": output[:OUTPUT_PREVIEW_CHARS],
        }
    )


# --------------------------------------------------------------------------- #
# Approval prompt rendering (shared by the in-wrapper prompt, CLI and graph)
# --------------------------------------------------------------------------- #
def format_prompt_lines(tool_name: str, resolved_args: dict[str, Any], tier: RiskTier | str) -> list[str]:
    lines = [f"Tool:      {tool_name}", f"Risk tier: {RiskTier(tier).value}", "Arguments:"]
    if not resolved_args:
        return lines + ["  (none)"]
    for key, value in resolved_args.items():
        shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        lines.append(f"  {key}: {shown}")
    return lines


def _ask_interactive(tool_name: str, resolved_args: dict[str, Any], tier: RiskTier) -> bool:
    """Print the guardrail prompt and read one line from stdin. Default N."""
    try:
        print(f"\nPermission required — {tool_name}")
        for line in format_prompt_lines(tool_name, resolved_args, tier):
            print(f"  {line}")
        print(" ", end="", flush=True)
        try:
            answer = sys.stdin.readline().strip()
        except (EOFError, KeyboardInterrupt, OSError):
            answer = ""
        if not answer:
            print()
            return False
        if tier is RiskTier.DESTRUCTIVE:
            return answer == DESTRUCTIVE_CONFIRM_WORD
        return answer.lower() in ("y", "yes")
    except Exception:
        logger.exception("Guardrail prompt failed; denying by default")
        return False


# --------------------------------------------------------------------------- #
# Core executor
# --------------------------------------------------------------------------- #
def execute_guarded(tool_name: str, raw_args: dict[str, Any], handler: Callable[[], ToolResult | Any]) -> str:
    """Run one guarded tool call through policy, approval, execution and auditing."""
    started = time.perf_counter()
    spec = _REGISTRY.get(tool_name)
    tier = spec.tier_for(raw_args) if spec is not None else RiskTier.READ
    resolved_args = spec.resolve(raw_args) if spec is not None else dict(raw_args)

    def finish(result: ToolResult, decision: str = "approved") -> str:
        output = result.to_json()
        status = "timeout" if result.timed_out else ("ok" if result.ok else "error")
        _audit(tool_name, raw_args, tier, decision, status,
               int((time.perf_counter() - started) * 1000), output)
        return output

    # 0. Policy hard-block (never prompted, always denied).
    block_reason = spec.block_reason(raw_args) if spec is not None else None
    if block_reason:
        return finish(fail(block_reason), decision="denied")

    # 1. Approval.
    approved = True if is_preapproved() else _ask_interactive(tool_name, resolved_args, tier)
    if not approved:
        return finish(fail("Permission denied by user. The action was NOT performed."), decision="denied")

    # 2. Execution.
    try:
        produced = handler()
        result = produced if isinstance(produced, ToolResult) else ok(produced)
    except ToolTimeout as exc:
        result = fail(str(exc), timed_out=True)
    except Exception as exc:  # defensive: never crash the agent
        logger.exception("Guarded tool %s failed", tool_name)
        result = fail(f"{type(exc).__name__}: {exc}")

    # 3. Audit + return.
    return finish(result)


def guarded_tool(
    *,
    tier: RiskTier | str,
    schema: type[BaseModel],
    resolver: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    tier_resolver: Callable[[dict[str, Any]], RiskTier | str] | None = None,
    precheck: Callable[[dict[str, Any]], str | None] | None = None,
    name: str | None = None,
) -> Callable[[Callable[..., ToolResult]], BaseTool]:
    """Turn a plain function into a LangChain tool wrapped by the guardrails."""

    def decorator(fn: Callable[..., ToolResult]) -> BaseTool:
        tool_name = name or fn.__name__
        _REGISTRY[tool_name] = GuardedToolSpec(
            tool_name, RiskTier(tier), resolver=resolver, tier_resolver=tier_resolver, precheck=precheck
        )

        @functools.wraps(fn)
        def wrapper(**kwargs: Any) -> str:
            try:
                validated = schema.model_validate(kwargs).model_dump(mode="json")
            except Exception:
                validated = dict(kwargs)
            return execute_guarded(tool_name, validated, lambda: fn(**validated))

        return StructuredTool(
            name=tool_name,
            description=(fn.__doc__ or tool_name).strip(),
            args_schema=schema,
            func=wrapper,
        )

    return decorator


__all__ = [
    "DESTRUCTIVE_CONFIRM_WORD",
    "GuardedToolSpec",
    "RiskTier",
    "ToolResult",
    "ToolTimeout",
    "append_audit",
    "block_reason_for",
    "execute_guarded",
    "fail",
    "format_prompt_lines",
    "guarded_tool",
    "is_guarded_tool",
    "is_preapproved",
    "ok",
    "preapproved",
    "requires_typed_yes",
    "resolve_args",
    "tier_for",
]
