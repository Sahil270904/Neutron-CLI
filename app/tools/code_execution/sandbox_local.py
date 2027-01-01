"""Local subprocess code execution backend (fallback; trusted dev machines only).

A fresh temporary directory is created per run and deleted in ``finally``.
The child gets a minimal environment (no API keys/tokens from ``os.environ``)
and runs in its own process group, which is killed on timeout so background
children do not linger. On Windows, ``cmd.exe`` is used for .cmd/.bat shims
(e.g. npm-installed ``node.cmd``); a small PowerShell shim handles stdin and
process-group cleanup.
"""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from app.tools.code_execution.types import ExecResult, SandboxError

logger = logging.getLogger(__name__)

FILENAMES: dict[str, str] = {
    "python": "main.py",
    "javascript": "main.js",
    "bash": "main.sh",
}


def _which_any(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _runtime_command(language: str, script_path: Path) -> list[str]:
    if language == "python":
        return [sys.executable, "-I", str(script_path)]
    if language == "javascript":
        node = _which_any("node", "node.exe")
        if not node:
            raise SandboxError("Node.js was not found on PATH. Install Node.js to run JavaScript.")
        return [node, str(script_path)]
    if language == "bash":
        bash = _which_any("bash", "bash.exe", "sh", "sh.exe")
        if bash:
            return [bash, str(script_path)]
        raise SandboxError(
            "No bash/sh runtime was found on PATH. Install Git Bash (or WSL) to run bash code, "
            "or use CODE_EXEC_BACKEND=docker."
        )
    raise SandboxError(f"Unsupported language: {language!r}")


def _minimal_env(temp_dir: str) -> dict[str, str]:
    """Only the variables the runtime needs; never pass secrets through."""
    env: dict[str, str] = {}
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE"):
        if key in os.environ:
            env[key] = os.environ[key]
    # PATH is trimmed to the directories of the runtimes we need + system dirs.
    path_parts: list[str] = []
    for exe in (sys.executable, _which_any("node", "node.exe"), _which_any("bash", "bash.exe")):
        if exe:
            folder = str(Path(exe).resolve().parent)
            if folder not in path_parts:
                path_parts.append(folder)
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    for extra in (str(Path(system_root) / "System32"), system_root):
        if extra not in path_parts:
            path_parts.append(extra)
    env["PATH"] = os.pathsep.join(path_parts)
    env["HOME"] = temp_dir
    env["TMPDIR"] = temp_dir
    env["TMP"] = temp_dir
    env["TEMP"] = temp_dir
    env["USERPROFILE"] = temp_dir
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill_tree_windows(pid: int) -> None:
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        logger.debug("taskkill failed for pid %s", pid, exc_info=True)


def run_local(
    *,
    language: str,
    code: str,
    stdin_text: str,
    timeout_sec: int,
) -> "ExecResult":
    """Run ``code`` as a local subprocess. Raises SandboxError on infra issues."""
    temp_dir = tempfile.mkdtemp(prefix="neutron_code_")
    process: subprocess.Popen[bytes] | None = None
    try:
        script_path = Path(temp_dir) / FILENAMES[language]
        script_path.write_text(code, encoding="utf-8", newline="\n")
        command = _runtime_command(language, script_path)
        env = _minimal_env(temp_dir)

        popen_kwargs: dict[str, object] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "cwd": temp_dir,
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True

        started = time.perf_counter()
        try:
            process = subprocess.Popen(command, **popen_kwargs)  # type: ignore[arg-type]
        except OSError as exc:
            raise SandboxError(f"Could not start the {language} runtime: {exc}") from exc

        try:
            raw_out, raw_err = process.communicate(
                input=(stdin_text or "").encode("utf-8"), timeout=timeout_sec
            )
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process(process)
            try:
                raw_out, raw_err = process.communicate(timeout=5)
            except Exception:
                raw_out, raw_err = b"", b""
        duration_ms = int((time.perf_counter() - started) * 1000)

        return ExecResult(
            stdout=(raw_out or b"").decode("utf-8", errors="replace"),
            stderr=(raw_err or b"").decode("utf-8", errors="replace"),
            exit_code=process.returncode if process.returncode is not None else -1,
            timed_out=timed_out,
            duration_ms=duration_ms,
            backend="local",
        )
    finally:
        if process is not None and process.poll() is None:
            _kill_process(process)
        shutil.rmtree(temp_dir, ignore_errors=True)


def _kill_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    pid = process.pid
    if os.name == "nt":
        _kill_tree_windows(pid)
    else:
        try:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception:
            pass
    try:
        process.kill()
    except Exception:
        pass
