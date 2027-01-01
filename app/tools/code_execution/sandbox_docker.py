"""Isolated Docker code execution backend (preferred for ``run_code``).

Each run starts a fresh ephemeral container (``--rm``) with strict isolation:

  * ``--network none`` unless ``CODE_EXEC_ALLOW_NETWORK=true``
  * read-only root filesystem + size-limited writable tmpfs at /tmp
  * memory / swap, CPU, and PID limits
  * unprivileged user (nobody) where the image supports it
  * the container is force-removed if it exceeds the timeout

The code is mounted read-only from a host temp directory and executed by the
language's interpreter. If Docker is missing or the image cannot be run, the
runner reports an infrastructure error (the local fallback is never used
silently).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from app.tools.code_execution.types import ExecResult, SandboxError

logger = logging.getLogger(__name__)

DOCKER_IMAGES: dict[str, str] = {
    "python": "python:3.12-slim",
    "javascript": "node:20-slim",
    "bash": "alpine:3.20",
}

FILENAMES: dict[str, str] = {
    "python": "main.py",
    "javascript": "main.js",
    "bash": "main.sh",
}

# Entrypoint commands per language (code file is mounted at /code/<file>).
_COMMANDS: dict[str, list[str]] = {
    "python": ["python", "-I", "/code/main.py"],
    "javascript": ["node", "/code/main.js"],
    "bash": ["sh", "/code/main.sh"],
}

# Images whose default user is root but that ship an unprivileged "nobody" user.
_NOBODY_IMAGES = frozenset({"python:3.12-slim", "node:20-slim"})


def _docker_command() -> str | None:
    return shutil.which("docker")


def docker_available() -> bool:
    """True when a Docker CLI and a reachable daemon are available."""
    exe = _docker_command()
    if not exe:
        return False
    try:
        proc = subprocess.run(
            [exe, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _build_args(
    *,
    exe: str,
    image: str,
    language: str,
    host_dir: str,
    container_name: str,
    allow_network: bool,
) -> list[str]:
    args: list[str] = [exe, "run", "--rm", "--name", container_name]
    args += ["--network", "bridge" if allow_network else "none"]
    args += ["--read-only"]
    args += ["--tmpfs", "/tmp:rw,noexec,nosuid,size=64m"]
    args += ["--memory", "512m", "--memory-swap", "512m"]
    args += ["--cpus", "1.0"]
    args += ["--pids-limit", "64"]
    if image in _NOBODY_IMAGES:
        args += ["--user", "65534:65534"]
    args += ["-e", "HOME=/tmp", "-e", "TMPDIR=/tmp", "-e", "PYTHONDONTWRITEBYTECODE=1"]
    # Code is mounted read-only at /code; the container root is read-only.
    args += ["-v", f"{host_dir}:/code:ro"]
    args += ["-w", "/tmp"]
    args += ["--stop-timeout", "1"]
    args += [image, *_COMMANDS[language]]
    return args


def run_docker(
    *,
    language: str,
    code: str,
    stdin_text: str,
    timeout_sec: int,
) -> ExecResult:
    """Run ``code`` in an ephemeral Docker container. Raises SandboxError on infra issues."""
    exe = _docker_command()
    if not exe:
        raise SandboxError(
            "Docker was not found on PATH. Install Docker Desktop (or set CODE_EXEC_BACKEND=local "
            "for trusted local development)."
        )
    image = DOCKER_IMAGES[language]
    filename = FILENAMES[language]
    container_name = f"neutron-run-{uuid.uuid4().hex[:12]}"
    allow_network = bool(_settings_allow_network())

    host_dir = tempfile.mkdtemp(prefix="neutron_code_")
    try:
        (Path(host_dir) / filename).write_text(code, encoding="utf-8", newline="\n")
        try:
            os.chmod(host_dir, 0o755)
            os.chmod(Path(host_dir) / filename, 0o644)
        except OSError:
            pass

        args = _build_args(
            exe=exe,
            image=image,
            language=language,
            host_dir=os.path.abspath(host_dir),
            container_name=container_name,
            allow_network=allow_network,
        )
        started = time.perf_counter()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
        try:
            raw_out, raw_err = proc.communicate(
                input=(stdin_text or "").encode("utf-8"), timeout=timeout_sec
            )
            timed_out = False
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_container(exe, container_name)
            try:
                proc.kill()
            except OSError:
                pass
            try:
                raw_out, raw_err = proc.communicate(timeout=5)
            except Exception:
                raw_out, raw_err = b"", b""
        duration_ms = int((time.perf_counter() - started) * 1000)

        stdout = (raw_out or b"").decode("utf-8", errors="replace")
        stderr = (raw_err or b"").decode("utf-8", errors="replace")
        exit_code = proc.returncode if proc.returncode is not None else -1

        if not timed_out and exit_code == 125 and "docker" in stderr.lower():
            # Docker CLI-level failure (daemon down, image missing, bad flag).
            raise SandboxError(_docker_failure_hint(stderr))

        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            timed_out=timed_out,
            duration_ms=duration_ms,
            backend="docker",
        )
    finally:
        shutil.rmtree(host_dir, ignore_errors=True)


def _kill_container(exe: str, container_name: str) -> None:
    try:
        subprocess.run(
            [exe, "rm", "-f", container_name],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        logger.debug("Could not remove container %s", container_name, exc_info=True)


def _docker_failure_hint(stderr: str) -> str:
    low = (stderr or "").lower()
    if "cannot connect to the docker daemon" in low or "is the docker daemon running" in low:
        return "Docker daemon is not running. Start Docker Desktop and try again."
    if "unable to find image" in low or "pull access denied" in low or "no such image" in low:
        return (
            "Docker could not find/pull the sandbox image. Pull it once with: "
            "docker pull python:3.12-slim (or node:20-slim / alpine:3.20)."
        )
    return f"Docker failed to run the sandbox: {(stderr or '').strip()[:400]}"


def _settings_allow_network() -> bool:
    from app.config import get_settings

    return bool(get_settings().code_exec_allow_network)


def pull_hint(language: str) -> str:
    return f"docker pull {DOCKER_IMAGES.get(language, DOCKER_IMAGES['python'])}"
