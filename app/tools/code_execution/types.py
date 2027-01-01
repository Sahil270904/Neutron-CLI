"""Shared result/error types for the code execution backends."""

from __future__ import annotations

from dataclasses import dataclass


class SandboxError(RuntimeError):
    """Infrastructure/sandbox failure (not a script failure)."""


@dataclass(slots=True)
class ExecResult:
    stdout: str
    stderr: str
    exit_code: int
    timed_out: bool
    duration_ms: int
    backend: str = "docker"
