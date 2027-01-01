"""Unified code execution entrypoint with output truncation.

Picks the configured backend (``CODE_EXEC_BACKEND=docker`` preferred,
``local`` for trusted dev machines), clamps the timeout to
``CODE_EXEC_MAX_TIMEOUT_SEC`` and truncates large stdout/stderr keeping the
head and tail so tracebacks at the end stay visible.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import get_settings
from app.tools.code_execution.sandbox_docker import ExecResult, SandboxError, pull_hint
from app.tools.code_execution.sandbox_local import run_local

logger = logging.getLogger(__name__)

SUPPORTED_LANGUAGES = ("python", "javascript", "bash")


def truncate_output(text: str, limit: int) -> tuple[str, bool]:
    """Keep the head and tail of ``text`` when longer than ``limit`` characters."""
    if limit < 20:
        limit = 20
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.6)
    tail = limit - head
    omitted = len(text) - head - tail
    marker = f"\n\n...[truncated: {omitted:,} chars omitted]...\n\n"
    return text[:head].rstrip() + marker + text[-tail:].lstrip(), True


def _ok(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _error(message: str, language: str | None = None, backend: str | None = None) -> str:
    payload: dict[str, Any] = {"ok": False, "message": message}
    if language:
        payload["language"] = language
    if backend:
        payload["backend"] = backend
    return _ok(payload)


def run_code_impl(
    *,
    language: str,
    code: str,
    timeout: int | None = None,
    stdin_text: str = "",
) -> str:
    settings = get_settings()
    language = (language or "").strip().lower()
    if language not in SUPPORTED_LANGUAGES:
        return _error(
            f"Unsupported language {language!r}. Supported: {', '.join(SUPPORTED_LANGUAGES)}.",
            language,
        )

    backend = settings.code_exec_backend
    max_timeout = max(1, int(settings.code_exec_max_timeout_sec))
    default_timeout = max(1, int(settings.code_exec_default_timeout_sec))
    effective_timeout = timeout if timeout is not None else default_timeout
    effective_timeout = max(1, min(int(effective_timeout), max_timeout))

    try:
        if backend == "docker":
            from app.tools.code_execution.sandbox_docker import run_docker

            result: ExecResult = run_docker(
                language=language,
                code=code,
                stdin_text=stdin_text,
                timeout_sec=effective_timeout,
            )
        else:
            logger.warning(
                "run_code is using the LOCAL subprocess backend (CODE_EXEC_BACKEND=local). "
                "Code runs directly on this machine; use Docker in untrusted environments."
            )
            result = run_local(
                language=language,
                code=code,
                stdin_text=stdin_text,
                timeout_sec=effective_timeout,
            )
    except SandboxError as exc:
        message = str(exc)
        if backend == "docker":
            message += f" (pre-pull an image with: {pull_hint(language)})"
        return _error(message, language=language, backend=backend)
    except Exception as exc:  # defensive: never crash the agent
        logger.exception("run_code failed unexpectedly")
        return _error(f"Unexpected sandbox error: {exc}", language=language, backend=backend)

    limit = max(100, int(settings.code_exec_max_output_chars))
    raw_stdout = result.stdout.replace("\r\n", "\n").replace("\r", "\n")
    raw_stderr = result.stderr.replace("\r\n", "\n").replace("\r", "\n")
    stdout, out_truncated = truncate_output(raw_stdout, limit)
    stderr, err_truncated = truncate_output(raw_stderr, limit)
    if result.timed_out:
        note = f"\n[Execution timed out after {effective_timeout}s and was terminated.]"
        if note not in stderr:
            stderr = (stderr.rstrip() + note) if stderr.strip() else note.strip()

    payload: dict[str, Any] = {
        "ok": True,
        "language": language,
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": result.exit_code,
        "timed_out": bool(result.timed_out),
        "truncated": bool(out_truncated or err_truncated),
        "duration_ms": int(result.duration_ms),
        "backend": result.backend,
    }
    if result.timed_out:
        payload["timeout_sec"] = effective_timeout
    return _ok(payload)
