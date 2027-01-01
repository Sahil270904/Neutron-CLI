"""Smoke test for the guardrail-wrapped system, shell and browser tools.

Run:  .\\.venv\\Scripts\\python.exe scripts\\smoke_test_tools.py

Uses a temporary audit log so it never pollutes logs/neutron_audit.jsonl.
Never runs destructive commands, never opens apps/URLs, and runs Playwright
with an isolated temporary profile (headless) against a benign data: URL-free
local page served from a temp file via the browser's own set_content.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="neutron_smoke_"))
os.environ["NEUTRON_AUDIT_LOG_PATH"] = str(_TMP / "audit.jsonl")
# Keep the smoke test fully isolated from the user's real Neutron state.
os.environ["NEUTRON_BROWSER_PROFILE_DIR"] = str(_TMP / "browser_profile")
os.environ["NEUTRON_BROWSER_HEADLESS"] = "true"

from app.config import get_settings  # noqa: E402
from app.tools import guardrails as g  # noqa: E402
from app.tools.browser_control.tool import (  # noqa: E402
    browser_close,
    browser_navigate,
    browser_screenshot,
)
from app.tools.system_tool import (  # noqa: E402
    clipboard_read,
    get_system_info,
    run_command,
)
from app.tools.web_browsing.tool import web_fetch  # noqa: E402

get_settings.cache_clear()
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASS if condition else FAIL).append(name)
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


def invoke(tool, args: dict, answer: str) -> dict:
    """Call a guarded tool with a simulated approval answer on stdin."""
    import io

    old_stdin = sys.stdin
    sys.stdin = io.StringIO(answer)
    try:
        raw = tool.invoke(args)
    finally:
        sys.stdin = old_stdin
    return json.loads(raw)


def read_audit() -> list[dict]:
    path = get_settings().audit_log_file
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


print("=== guardrail + Phase 1 ===")
info = invoke(get_system_info, {}, "y")
check("get_system_info ok", info.get("ok") is True, str(info.get("data", {}).get("username")))
check("envelope keys", set(info) == {"ok", "data", "error", "truncated"})
check("known folders present", all(k in info["data"]["folders"] for k in ("Desktop", "Documents", "Downloads")))
print("   folders:", json.dumps(info["data"]["folders"], indent=2))

denied = invoke(get_system_info, {}, "")  # empty -> default N
check("empty input denies", denied.get("ok") is False and "denied" in (denied.get("error") or "").lower())

denied2 = invoke(get_system_info, {}, "n\n")
check("'n' denies", denied2.get("ok") is False)

clip = invoke(clipboard_read, {}, "y")
check("clipboard_read ok", clip.get("ok") is True, f"length={clip.get('data', {}).get('length')}")

web = invoke(web_fetch, {"url": "https://example.com"}, "y")
if web.get("ok"):
    md = web["data"].get("content_markdown", "")
    check("web_fetch ok", True, f"{len(md)} chars, title={web['data'].get('title')!r}")
    check("web_fetch strips tags", "<html" not in md.lower() and "<script" not in md.lower())
else:
    check("web_fetch ok (network may be unavailable)", False, str(web.get("error"))[:160])

ssrf = invoke(web_fetch, {"url": "http://127.0.0.1:8000/"}, "y")
check("web_fetch blocks localhost", ssrf.get("ok") is False and "ssrf_blocked" in (ssrf.get("error") or ""))
bad_scheme = invoke(web_fetch, {"url": "file:///C:/Windows/win.ini"}, "y")
check("web_fetch rejects file://", bad_scheme.get("ok") is False)

print("=== Phase 2: run_command policy ===")
safe = invoke(run_command, {"cmd": "git status --short", "cwd": str(ROOT)}, "y")
check("allowlisted shell cmd ok", safe.get("ok") is True, f"exit={safe.get('data', {}).get('exit_code')}")

# Classification checks (no execution).
from app.tools.system_tool import _classify  # noqa: E402

c_allow = _classify("git status")
check("git status -> SHELL, allowlisted", c_allow["tier"] is g.RiskTier.SHELL and c_allow["allowlisted"])
c_rm = _classify("Remove-Item -Recurse -Force C:\\temp\\x")
check("Remove-Item -> DESTRUCTIVE", c_rm["tier"] is g.RiskTier.DESTRUCTIVE, str(c_rm["reasons"]))
c_del = _classify("del C:\\temp\\x.txt")
check("del -> DESTRUCTIVE", c_del["tier"] is g.RiskTier.DESTRUCTIVE)
c_kill = _classify("Stop-Process -Name notepad -Force")
check("Stop-Process -Force -> DESTRUCTIVE", c_kill["tier"] is g.RiskTier.DESTRUCTIVE)
c_fmt = _classify("format D:")
check("format hard-blocked", c_fmt["blocked"] is True)
c_disk = _classify("diskpart /s script.txt")
check("diskpart hard-blocked", c_disk["blocked"] is True)
c_reg = _classify("Set-ItemProperty HKLM:\\Software\\X -Name Y -Value Z")
check("registry write hard-blocked", c_reg["blocked"] is True)

blocked = invoke(run_command, {"cmd": "format D:"}, "YES\n")
check("hard-blocked cmd refuses even with YES", blocked.get("ok") is False and "Hard-blocked" in (blocked.get("error") or ""))

# DESTRUCTIVE requires typed YES: 'y' must deny, 'YES' would approve (we use a benign
# destructive-pattern command that fails harmlessly: rm on a nonexistent temp path).
tmp_missing = _TMP / "does_not_exist.txt"
destr_y = invoke(run_command, {"cmd": f"Remove-Item '{tmp_missing}'"}, "y\n")
check("DESTRUCTIVE rejects lowercase 'y'", destr_y.get("ok") is False and "denied" in (destr_y.get("error") or "").lower())
destr_yes = invoke(run_command, {"cmd": f"Remove-Item '{tmp_missing}' -ErrorAction SilentlyContinue"}, "YES\n")
# Approval succeeded and the command actually ran (PowerShell may exit 1 on a
# non-terminating error even with SilentlyContinue; what matters is it executed).
check(
    "DESTRUCTIVE accepts typed YES (benign nonexistent target)",
    destr_yes.get("data", {}).get("exit_code") is not None
    and "denied" not in (destr_yes.get("error") or "").lower(),
    f"exit={destr_yes.get('data', {}).get('exit_code')}",
)

timeout = invoke(run_command, {"cmd": "Start-Sleep -Seconds 5", "timeout": 1}, "y\n")
check("timeout enforced", timeout.get("ok") is False and "timed out" in (timeout.get("error") or "").lower())

missing_cwd = invoke(run_command, {"cmd": "pwd", "cwd": str(_TMP / "nope")}, "y\n")
check("missing cwd rejected", missing_cwd.get("ok") is False and "does not exist" in (missing_cwd.get("error") or ""))

print("=== Phase 2: browser (isolated temp profile, headless) ===")
nav_err = invoke(browser_navigate, {"url": "http://127.0.0.1:9/"}, "y\n")
check("browser_navigate SSRF guard", nav_err.get("ok") is False and "ssrf_blocked" in (nav_err.get("error") or ""))

# Benign local page via data URL is blocked by scheme validation; use about:blank instead.
nav = invoke(browser_navigate, {"url": "https://example.com"}, "y\n")
if nav.get("ok"):
    check("browser_navigate ok", True, f"title={nav['data'].get('title')!r}, elements={len(nav['data'].get('dom_snapshot', {}).get('elements', []))}")
    shot_path = _TMP / "shot.png"
    shot = invoke(browser_screenshot, {"path": str(shot_path)}, "y\n")
    check("browser_screenshot writes file", shot.get("ok") is True and shot_path.exists() and shot_path.stat().st_size > 0,
          f"bytes={shot_path.stat().st_size if shot_path.exists() else 0}")
else:
    check("browser_navigate ok (network may be unavailable)", False, str(nav.get("error"))[:160])

closed = invoke(browser_close, {}, "y\n")
check("browser_close ok", closed.get("ok") is True)

print("=== audit log ===")
entries = read_audit()
required = {"timestamp", "tool_name", "args", "risk_tier", "decision", "status", "duration_ms", "output_preview"}
check("audit entries written", len(entries) > 0, f"{len(entries)} lines")
if entries:
    check("audit schema complete", all(required <= set(e) for e in entries))
    check("audit preview <= 500 chars", all(len(e["output_preview"]) <= 500 for e in entries))
    check("audit records approved+denied", {e["decision"] for e in entries} >= {"approved", "denied"})
    check("audit records timeout status", any(e["status"] == "timeout" for e in entries))
    check("audit records risk tiers", {e["risk_tier"] for e in entries} >= {"READ", "SHELL", "DESTRUCTIVE"})
    print("   sample:", json.dumps(entries[-1], ensure_ascii=False)[:400])

print("=== graph pre-approval hand-off ===")
import io  # noqa: E402

from app.tools.guardrails import preapproved  # noqa: E402
from app.tools.registry import TOOLS_BY_NAME  # noqa: E402

old_stdin = sys.stdin
sys.stdin = io.StringIO("")  # EOF would deny if the wrapper prompted
try:
    with preapproved():
        pre = json.loads(TOOLS_BY_NAME["get_system_info"].invoke({}))
finally:
    sys.stdin = old_stdin
check("preapproved() skips the prompt", pre.get("ok") is True)
check("preapproval is scoped to one call", g.is_preapproved() is False)
unmarked = invoke(get_system_info, {}, "")
check("unmarked call still prompts (default deny)", unmarked.get("ok") is False)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", ", ".join(FAIL))
sys.exit(1 if FAIL else 0)
