"""System & shell tools behind the shared execution guardrail.

Phase 1: ``get_system_info`` (READ), ``clipboard_read`` (READ),
``clipboard_write`` (LAUNCH), ``open_app`` (LAUNCH), ``open_url`` (LAUNCH).
Phase 2: ``run_command`` (SHELL, escalated to DESTRUCTIVE for destructive
patterns; hard-blocks format/diskpart/registry writes unless enabled in .env).

Every tool is wrapped by ``app.tools.guardrails.guarded_tool`` so the approval
prompt, audit log and ``{"ok", "data", "error", "truncated"}`` envelope are
applied consistently. No screen capture, mouse or keyboard automation exists.
"""

from __future__ import annotations

import base64
import getpass
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.config import PROJECT_ROOT, get_settings
from app.tools import guardrails as g
from app.tools.fs_permissions import _known_folders
from app.tools.schemas import (
    ClipboardReadArgs,
    ClipboardWriteArgs,
    GetSystemInfoArgs,
    OpenAppArgs,
    OpenUrlArgs,
    RunCommandArgs,
)

# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #
_KNOWN_FOLDER_LABELS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos")


def _powershell_exe() -> str:
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    if found:
        return found
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _run_ps(script: str, *, timeout: float = 20.0, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a fixed PowerShell script as an argument list (never shell=True)."""
    return subprocess.run(
        [_powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", script],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        shell=False,
    )


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _last_pid(stdout: str | None) -> int | None:
    for line in reversed((stdout or "").strip().splitlines()):
        if line.strip().isdigit():
            return int(line.strip())
    return None


def _ps_error(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip() or "unknown error"


# --------------------------------------------------------------------------- #
# get_system_info (READ)
# --------------------------------------------------------------------------- #
@g.guarded_tool(tier=g.RiskTier.READ, schema=GetSystemInfoArgs, resolver=lambda _a: {})
def get_system_info() -> g.ToolResult:
    """Return the current Windows username, hostname and real known-folder paths.

    Use this before file operations so Desktop/Documents/Downloads always resolve
    to the active folder (e.g. OneDrive Desktop) rather than a stale profile path.
    Returns JSON data: username, hostname, platform, home, folders{...}.
    """
    home = Path.home()
    known = _known_folders()
    folders = {label: str(known.get(label.lower()) or home / label) for label in _KNOWN_FOLDER_LABELS}
    return g.ok(
        {
            "username": os.environ.get("USERNAME") or os.environ.get("USER") or getpass.getuser(),
            "hostname": socket.gethostname(),
            "platform": f"{os.name} / {sys.platform}",
            "home": str(home),
            "folders": folders,
        }
    )


# --------------------------------------------------------------------------- #
# Clipboard (READ / LAUNCH)
# --------------------------------------------------------------------------- #
@g.guarded_tool(tier=g.RiskTier.READ, schema=ClipboardReadArgs, resolver=lambda _a: {})
def clipboard_read() -> g.ToolResult:
    """Read the current text contents of the Windows clipboard (up to 20,000 chars)."""
    limit = 20_000
    try:
        cp = _run_ps("Get-Clipboard -Raw")
    except subprocess.TimeoutExpired:
        raise g.ToolTimeout("Clipboard read timed out.")
    text = (cp.stdout or "").rstrip("\r\n")
    if cp.returncode != 0 and not text:
        return g.fail(f"Get-Clipboard failed: {_ps_error(cp)}")
    truncated = len(text) > limit
    return g.ok({"text": text[:limit], "length": len(text), "truncated": truncated}, truncated=truncated)


@g.guarded_tool(
    tier=g.RiskTier.LAUNCH,
    schema=ClipboardWriteArgs,
    resolver=lambda a: {"text": str(a.get("text", ""))},
)
def clipboard_write(text: str) -> g.ToolResult:
    """Replace the Windows clipboard contents with the exact provided text."""
    try:
        proc = _run_ps("Set-Clipboard -Value ([Console]::In.ReadToEnd())", stdin=text)
    except subprocess.TimeoutExpired:
        raise g.ToolTimeout("Clipboard write timed out.")
    if proc.returncode != 0:
        return g.fail(f"Set-Clipboard failed: {_ps_error(proc)}")
    return g.ok({"length": len(text), "written": True})


# --------------------------------------------------------------------------- #
# App launcher aliases (LAUNCH)
# --------------------------------------------------------------------------- #
_BRAVE = [
    r"{LOCALAPPDATA}\BraveSoftware\Brave-Browser\Application\brave.exe",
    r"{PROGRAMFILES}\BraveSoftware\Brave-Browser\Application\brave.exe",
    r"{PROGRAMFILES(X86)}\BraveSoftware\Brave-Browser\Application\brave.exe",
]
_VSCODE = [
    r"{LOCALAPPDATA}\Programs\Microsoft VS Code\Code.exe",
    r"{PROGRAMFILES}\Microsoft VS Code\Code.exe",
]
_EDGE = [
    r"{PROGRAMFILES(X86)}\Microsoft\Edge\Application\msedge.exe",
    r"{PROGRAMFILES}\Microsoft\Edge\Application\msedge.exe",
]
_APP_ALIASES: dict[str, list[str]] = {
    "brave": _BRAVE,
    "brave-browser": _BRAVE,
    "notepad": [r"{WINDIR}\System32\notepad.exe"],
    "vscode": _VSCODE,
    "code": _VSCODE,
    "explorer": [r"{WINDIR}\explorer.exe"],
    "cmd": [r"{WINDIR}\System32\cmd.exe"],
    "powershell": [r"{WINDIR}\System32\WindowsPowerShell\v1.0\powershell.exe"],
    "pwsh": [r"{PROGRAMFILES}\PowerShell\7\pwsh.exe"],
    "calculator": [r"{WINDIR}\System32\calc.exe"],
    "calc": [r"{WINDIR}\System32\calc.exe"],
    "paint": [r"{WINDIR}\System32\mspaint.exe"],
    "mspaint": [r"{WINDIR}\System32\mspaint.exe"],
    "chrome": [
        r"{PROGRAMFILES}\Google\Chrome\Application\chrome.exe",
        r"{PROGRAMFILES(X86)}\Google\Chrome\Application\chrome.exe",
        r"{LOCALAPPDATA}\Google\Chrome\Application\chrome.exe",
    ],
    "msedge": _EDGE,
    "edge": _EDGE,
    "firefox": [
        r"{PROGRAMFILES}\Mozilla Firefox\firefox.exe",
        r"{PROGRAMFILES(X86)}\Mozilla Firefox\firefox.exe",
    ],
    "terminal": [r"{LOCALAPPDATA}\Microsoft\WindowsApps\wt.exe"],
    "wt": [r"{LOCALAPPDATA}\Microsoft\WindowsApps\wt.exe"],
}


def _expand_path(template: str) -> str:
    # Resolve both %VAR% and $env:VAR-style placeholders via the environment.
    return os.path.normpath(re.sub(r"{([^}]+)}", lambda m: os.environ.get(m.group(1), ""), template))


def _resolve_app(app: str) -> Path | None:
    """Map an alias or explicit executable to an existing path (None if not found)."""
    raw = (app or "").strip().strip('"')
    if not raw:
        return None
    if raw.lower() in _APP_ALIASES:
        for template in _APP_ALIASES[raw.lower()]:
            candidate = Path(_expand_path(template))
            if candidate.is_file():
                return candidate
        return None
    path = Path(os.path.expandvars(raw)).expanduser()
    if path.is_file():
        return path.resolve(strict=False)
    found = shutil.which(raw)
    return Path(found) if found else None


def _describe_app(app: str, args: list[str] | None) -> dict[str, Any]:
    target = _resolve_app(app)
    display: dict[str, Any] = {"app": app, "executable": str(target) if target else None}
    if target is None:
        display["warning"] = "Application not found; launch will fail."
    if args:
        display["args"] = list(args)
    return display


def _start_process(target: Path | None, arg_list: list[str], *, timeout: float = 20.0) -> int | None:
    """Launch via Start-Process. With no target, arg_list[0] is the URL (system default)."""
    quoted = ", ".join(_ps_quote(x) for x in arg_list)
    file_path = _ps_quote(arg_list[0]) if target is None else _ps_quote(str(target))
    script = f"$p = Start-Process -FilePath {file_path}"
    if target is not None and quoted:
        script += f" -ArgumentList @({quoted})"
    script += " -PassThru; $p.Id"
    proc = _run_ps(script, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(_ps_error(proc))
    return _last_pid(proc.stdout)


@g.guarded_tool(
    tier=g.RiskTier.LAUNCH,
    schema=OpenAppArgs,
    resolver=lambda a: _describe_app(str(a.get("app", "")), a.get("args")),
)
def open_app(app: str, args: list[str] | None = None) -> g.ToolResult:
    """Launch an application on Windows via Start-Process (no shell=True).

    `app` is a friendly alias (brave, notepad, vscode/code, explorer, cmd,
    powershell, calculator, paint, chrome, edge, firefox, terminal) or an
    explicit executable path; `args` is an optional argument list.
    Returns JSON data: app, executable, pid, args.
    """
    target = _resolve_app(app)
    if target is None:
        return g.fail(f"Application {app!r} was not found (no alias match, file does not exist, or not on PATH).")
    arg_list = [str(x) for x in (args or [])]
    try:
        pid = _start_process(target, arg_list)
    except subprocess.TimeoutExpired:
        raise g.ToolTimeout("Application launch timed out.")
    except RuntimeError as exc:
        return g.fail(f"Start-Process failed: {exc}")
    return g.ok({"app": app, "executable": str(target), "pid": pid, "args": arg_list})


# --------------------------------------------------------------------------- #
# open_url (LAUNCH)
# --------------------------------------------------------------------------- #
def _valid_http_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return ""
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    return cleaned if scheme in ("http", "https") and parts.hostname else ""


def _describe_url(args: dict[str, Any]) -> dict[str, Any]:
    browser = str(args.get("browser") or "brave")
    target = None if browser.strip().lower() in ("default", "system") else _resolve_app(browser)
    display: dict[str, Any] = {
        "url": _valid_http_url(str(args.get("url", ""))) or str(args.get("url", "")),
        "browser": browser,
        "executable": str(target) if target else None,
    }
    if target is None and browser.strip().lower() not in ("default", "system"):
        display["warning"] = "Browser not found; set fallback_to_default=true or choose another browser."
    return display


@g.guarded_tool(tier=g.RiskTier.LAUNCH, schema=OpenUrlArgs, resolver=_describe_url)
def open_url(url: str, browser: str = "brave", fallback_to_default: bool = False) -> g.ToolResult:
    """Open an http(s) URL in a chosen browser (default Brave) via Start-Process.

    Only http:// and https:// URLs are accepted. Uses the system default browser
    only when `fallback_to_default=true` and the requested browser is missing.
    Returns JSON data: url, browser, executable, pid, fallback_used.
    """
    cleaned = _valid_http_url(url)
    if not cleaned:
        return g.fail("Invalid URL: only absolute http:// or https:// URLs are allowed.")
    key = (browser or "brave").strip().lower()
    default_ok = key in ("default", "system")
    target = None if default_ok else _resolve_app(key)
    if target is None and not default_ok and not fallback_to_default:
        return g.fail(f"Browser {browser!r} is not installed. Set fallback_to_default=true to use the system default.")
    try:
        pid = _start_process(target, [cleaned])
    except subprocess.TimeoutExpired:
        raise g.ToolTimeout("URL launch timed out.")
    except RuntimeError as exc:
        return g.fail(f"Could not open URL: {exc}")
    return g.ok(
        {
            "url": cleaned,
            "browser": key,
            "executable": str(target) if target else "system-default",
            "pid": pid,
            "fallback_used": bool(target is None and not default_ok),
        }
    )


# --------------------------------------------------------------------------- #
# run_command (SHELL / DESTRUCTIVE)
# --------------------------------------------------------------------------- #
_ALLOWLIST: frozenset[str] = frozenset(
    {
        "git", "python", "python3", "py", "pip", "node", "npm", "npx", "dir", "ls",
        "get-childitem", "gci", "get-content", "gc", "cat", "type", "select-string",
        "sls", "whoami", "pwd", "get-location", "gl", "echo", "write-output",
        "where", "which", "test-path", "get-date", "hostname", "ipconfig", "tasklist",
        "docker", "uv", "pytest", "ruff", "mypy", "tsc", "cargo", "go", "java", "dotnet",
    }
)
_NO_BOUNDARY = r"(?<![\w-])"
# (label, pattern, hard_block) — hard blocks require NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS=true.
_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("remove (rm/del/erase/rd/rmdir/Remove-Item)",
     re.compile(rf"(?i){_NO_BOUNDARY}(rm|del|erase|rd|rmdir|remove-item)(?![\w-])"), False),
    ("Stop-Process -Force",
     re.compile(r"(?i)(stop-process\b[^\n|;]*\s-force\b|(?<![\w-])kill\b[^\n|;]*\s-force\b|\btaskkill\b[^\n|;]*/f\b)"), False),
    ("icacls", re.compile(rf"(?i){_NO_BOUNDARY}icacls(?![\w-])"), False),
    ("takeown", re.compile(rf"(?i){_NO_BOUNDARY}takeown(?![\w-])"), False),
    ("shutdown", re.compile(rf"(?i){_NO_BOUNDARY}(shutdown|stop-computer)(?![\w-])"), False),
    ("Restart-Computer", re.compile(r"(?i)restart-computer"), False),
    ("registry write", re.compile(r"(?i)\b(set|new|remove|clear|rename)-item(property)?\b[^\n]*hklm:"), True),
    ("registry hive access",
     re.compile(r"(?i)(hk(lm|cu|cr|u|cc):|\breg(\.exe)?\s+(add|delete|import|load|restore|copy|save|unload)\b)"), False),
    ("service/process stop", re.compile(r"(?i)(stop-service|sc(\.exe)?\s+(stop|delete|config)|\bnet\s+stop\b)"), False),
    ("Move-Item/Rename-Item", re.compile(r"(?i)\b(move-item|rename-item)(?![\w-])"), False),
    ("disk volume operation", re.compile(r"(?i)(format-volume|clear-disk|initialize-disk)"), False),
    ("format", re.compile(r"(?i)(?<![\w-])format(\.com)?(?=[\s;/])"), True),
    ("diskpart", re.compile(r"(?i)(?<![\w-])diskpart(\.exe)?(?![\w-])"), True),
)
_SHELL_EXES = frozenset({"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe", "wscript", "cscript"})


def _classify(cmd: str) -> dict[str, Any]:
    """Return {tier, blocked, block_reason, reasons, allowlisted} for a command line."""
    text = (cmd or "").strip()
    hard: list[str] = []
    reasons: list[str] = []
    for label, pattern, is_hard in _PATTERNS:
        if pattern.search(text):
            (hard if is_hard else reasons).append(label)
    tokens = [t.strip('"\'').lower() for t in re.split(r"\s+", text) if t.strip()]
    if any(t in _SHELL_EXES for t in tokens[:3]) and not re.search(r"(?i)\bstart-process\b", text):
        reasons.append("shell interpreter")
    if hard and not get_settings().neutron_allow_hard_blocked_commands:
        return {
            "tier": g.RiskTier.DESTRUCTIVE,
            "blocked": True,
            "block_reason": (
                f"Hard-blocked command ({hard[0]}). Enable NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS=true "
                "in .env to permit it (it will still require typing YES)."
            ),
            "reasons": reasons + hard,
            "allowlisted": False,
        }
    first = tokens[0] if tokens else ""
    return {
        "tier": g.RiskTier.DESTRUCTIVE if (hard or reasons) else g.RiskTier.SHELL,
        "blocked": False,
        "block_reason": None,
        "reasons": reasons + hard,
        "allowlisted": first in _ALLOWLIST and not reasons and not hard,
    }


def _describe_command(args: dict[str, Any]) -> dict[str, Any]:
    cmd = str(args.get("cmd", ""))
    cwd = args.get("cwd")
    resolved_cwd = str(PROJECT_ROOT)
    if cwd:
        try:
            resolved_cwd = str(Path(str(cwd)).expanduser().resolve(strict=False))
        except Exception:
            resolved_cwd = str(cwd)
    info = _classify(cmd)
    display: dict[str, Any] = {
        "command": cmd,
        "cwd": resolved_cwd,
        "timeout_sec": int(args.get("timeout") or 30),
        "risk_classification": info["tier"].value,
        "allowlisted": info["allowlisted"],
    }
    if info["reasons"]:
        display["destructive_patterns"] = info["reasons"]
    if info["blocked"]:
        display["blocked"] = info["block_reason"]
    return display


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    note = f"\n...[truncated at {limit} chars]"
    return text[: max(0, limit - len(note))] + note, True


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
        else:
            proc.kill()
    except Exception:
        pass  # best effort; communicate() below still collects what it can


@g.guarded_tool(
    tier=g.RiskTier.SHELL,
    schema=RunCommandArgs,
    resolver=_describe_command,
    tier_resolver=lambda a: _classify(str(a.get("cmd", "")))["tier"],
    precheck=lambda a: _classify(str(a.get("cmd", "")))["block_reason"],
)
def run_command(cmd: str, cwd: str | None = None, timeout: int = 30) -> g.ToolResult:
    """Run a PowerShell command with guardrails (allowlist, destructive detection, hard timeout).

    Safe read/dev commands (git, python, pip, node, npm, dir, ls, Get-ChildItem,
    Get-Content, Select-String, whoami, pwd) are SHELL tier. Destructive patterns
    (rm, del, Remove-Item, rmdir, reg, Stop-Process -Force, icacls, takeown,
    shutdown, Restart-Computer, registry writes) escalate to DESTRUCTIVE and
    require typing YES. format, diskpart and registry writes are hard-blocked
    unless enabled in .env. Output is capped at 16 KB. Returns JSON data: stdout,
    stderr, exit_code, timed_out, cwd, command.
    """
    text = (cmd or "").strip()
    if not text:
        return g.fail("Command must not be empty.")
    info = _classify(text)
    if info["blocked"]:
        return g.fail(info["block_reason"])

    resolved_cwd = Path(PROJECT_ROOT)
    if cwd:
        try:
            candidate = Path(str(cwd)).expanduser().resolve(strict=False)
        except Exception as exc:
            return g.fail(f"Invalid cwd: {exc}")
        if not candidate.exists():
            return g.fail(f"Working directory does not exist: {candidate}")
        if not candidate.is_dir():
            return g.fail(f"Working directory is not a folder: {candidate}")
        resolved_cwd = candidate

    timeout_sec = max(1, min(int(timeout or 30), 120))
    encoded = base64.b64encode(text.encode("utf-16-le")).decode("ascii")
    proc = subprocess.Popen(
        [_powershell_exe(), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        cwd=str(resolved_cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:
            stdout, stderr = "", ""

    limit = 16 * 1024
    out_text, out_cut = _truncate(stdout or "", limit)
    remaining = max(0, limit - len(out_text))
    err_text, err_cut = _truncate(stderr or "", remaining) if remaining else ("", bool(stderr))
    truncated = out_cut or err_cut

    data = {
        "command": text,
        "cwd": str(resolved_cwd),
        "stdout": out_text,
        "stderr": err_text,
        "exit_code": None if timed_out else proc.returncode,
        "timed_out": timed_out,
    }
    if timed_out:
        return g.fail(f"Command timed out after {timeout_sec}s and was terminated.", data=data, timed_out=True, truncated=truncated)
    if proc.returncode != 0:
        return g.fail(f"Command exited with code {proc.returncode}.", data=data, truncated=truncated)
    return g.ok(data, truncated=truncated)
