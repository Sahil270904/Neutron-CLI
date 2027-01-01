"""Code Execution toolset: ``run_code`` (sandboxed multi-language runner)."""

from __future__ import annotations

from langchain_core.tools import tool

from app.tools.code_execution.runner import run_code_impl
from app.tools.schemas import RunCodeArgs


@tool(args_schema=RunCodeArgs)
def run_code(language: str, code: str, timeout: int | None = None, stdin: str = "") -> str:
    """Run a code snippet in a sandbox and return stdout, stderr and exit code.

    `language` is "python", "javascript", or "bash". `timeout` is seconds
    (default 30, hard-capped by config). `stdin` is optional text piped to the
    program. The user is asked to approve every execution before it runs.
    Returns JSON: ok, language, stdout, stderr, exit_code, timed_out, truncated,
    duration_ms, backend. ok is true whenever the sandbox ran the code, even
    if the script exited non-zero; ok is false only for sandbox/infra errors.
    """
    return run_code_impl(
        language=language,
        code=code,
        timeout=timeout,
        stdin_text=stdin or "",
    )
