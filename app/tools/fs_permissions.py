"""Filesystem permission gate helpers.

Backs the "full-device filesystem access with an interactive permission gate"
feature. There is NO directory allowlist: any valid path on the machine can be
targeted. Paths are always normalized with ``expanduser().resolve()`` so the
permission prompt shows the exact real target (no hidden ``..`` segments).

This module provides:
  * tool -> action mapping (LIST_DIR, READ_FILE, CREATE_FOLDER, WRITE_FILE, MOVE, DELETE)
  * path resolution + per-action target/scope-folder extraction
  * preview/warning text builders for the permission prompt (first ~10 lines,
    overwrite diff, file-vs-folder delete warnings, protected-path detection)
  * the in-memory, CLI-session-only "allow this action in this folder" allowlist
    (never persisted, never applies to DELETE)
  * append-only JSONL audit logging to ``.neutron/fs_audit.log`` (gitignored)
"""

from __future__ import annotations

import difflib
import json
import logging
import os
from collections.abc import Sequence
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.config import PROJECT_ROOT

logger = logging.getLogger(__name__)

FS_TOOL_ACTIONS: dict[str, str] = {
    "list_dir": "LIST_DIR",
    "read_text_file": "READ_FILE",
    "create_folder": "CREATE_FOLDER",
    "write_text_file": "WRITE_FILE",
    "move_or_rename": "MOVE",
    "delete_path": "DELETE",
}

# Which tool argument(s) hold the target path(s) - used for the [e] edit flow.
_EDIT_FIELDS: dict[str, list[str]] = {
    "list_dir": ["path"],
    "read_text_file": ["path"],
    "create_folder": ["folder_path"],
    "write_text_file": ["file_path"],
    "move_or_rename": ["src_path", "dst_path"],
    "delete_path": ["target_path"],
}

_PATH_LABELS: dict[str, list[str]] = {
    "list_dir": ["Folder"],
    "read_text_file": ["File"],
    "create_folder": ["Folder"],
    "write_text_file": ["File"],
    "move_or_rename": ["From", "To"],
    "delete_path": ["Target"],
}

AUDIT_LOG_PATH = PROJECT_ROOT / ".neutron" / "fs_audit.log"


def is_fs_tool(name: str | None) -> bool:
    return bool(name) and name in FS_TOOL_ACTIONS


def action_for(tool_name: str) -> str:
    return FS_TOOL_ACTIONS[tool_name]


# --------------------------------------------------------------------------- #
# Path resolution
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Known folders (Desktop, Documents, Downloads, ...)
# --------------------------------------------------------------------------- #
# With OneDrive "Known Folder Move" (or any relocated shell folder), the real
# Desktop/Documents/etc. live under e.g. C:\Users\<name>\OneDrive\Desktop, while
# C:\Users\<name>\Desktop still exists as an empty leftover. Paths typed by the
# LLM against the profile root would silently land in that leftover, so they
# are redirected to the folder Windows/Explorer actually shows.
_KNOWN_FOLDERS: dict[str, str] = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
    "favorites": "{1777F761-66D9-4B8A-87BD-8F800D591463}",
}


@lru_cache(maxsize=1)
def _known_folders() -> dict[str, Path]:
    """Map lowercase shell-folder names -> real shell-folder paths on this machine."""
    result: dict[str, Path] = {}

    if os.name == "nt":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            shell32 = ctypes.windll.shell32
            shell32.SHGetKnownFolderPath.argtypes = [
                ctypes.c_void_p,
                wintypes.DWORD,
                wintypes.HANDLE,
                ctypes.POINTER(ctypes.c_wchar_p),
            ]
            shell32.SHGetKnownFolderPath.restype = ctypes.c_long
            for name, guid in _KNOWN_FOLDERS.items():
                buf = ctypes.create_string_buffer(uuid.UUID(guid).bytes_le, 16)
                out = ctypes.c_wchar_p()
                hr = shell32.SHGetKnownFolderPath(ctypes.byref(buf), 0, None, ctypes.byref(out))
                try:
                    if hr == 0 and out.value:
                        result[name] = Path(out.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))
        except Exception:  # pragma: no cover - fall back to the Unix branch / no redirect
            logger.debug("Known-folder lookup failed", exc_info=True)
    else:
        for key, name in (
            ("desktop", "Desktop"),
            ("documents", "Documents"),
            ("downloads", "Downloads"),
            ("pictures", "Pictures"),
            ("music", "Music"),
            ("videos", "Videos"),
        ):
            candidate = Path.home() / name
            if candidate.is_dir():
                result[key] = candidate
    return result


def redirect_known_folder(path: Path) -> Path:
    """If ``path`` starts with a legacy profile shell folder (e.g. the unused
    ``C:\\Users\\<name>\\Desktop``), rebase it onto the real known folder.

    Only the shell-folder top-level segment is redirected (``.../Desktop/...``),
    and only when the known folder differs from it. The real folder is used
    as-is: no symlinks are created.
    """
    try:
        home = Path.home().resolve(strict=False)
        candidate = path.resolve(strict=False)
    except OSError:
        return path
    try:
        rel = candidate.relative_to(home)
    except ValueError:
        return path
    if not rel.parts:
        return path
    real = _known_folders().get(rel.parts[0].lower())
    if real is None or _norm(real) == _norm(candidate):
        return candidate
    try:
        # Already inside the real folder (e.g. OneDrive\Desktop\Desktop mentioned explicitly).
        if _is_within(candidate, real):
            return candidate
        return real.joinpath(*rel.parts[1:]).resolve(strict=False)
    except OSError:
        return candidate


def resolve_path(raw: str | os.PathLike[str]) -> Path:
    """Resolve any user/LLM-supplied path to its exact real target path.

    Expands ``~`` and environment variables, redirects legacy profile shell
    folders (``C:\\Users\\<name>\\Desktop`` etc.) to the real Windows known
    folders (e.g. the OneDrive Desktop Explorer actually shows), then resolves
    relative segments, ``..`` and symlinks (``strict=False`` so not-yet-existing
    targets still work for create/write/move destinations).
    """
    text = str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if not text:
        raise ValueError("Path must not be empty.")
    text = os.path.expandvars(text)
    resolved = Path(text).expanduser().resolve(strict=False)
    return redirect_known_folder(resolved)


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_within(path: Path, root: Path) -> bool:
    """True if ``path`` is ``root`` itself or lives inside ``root``."""
    try:
        p = _norm(path.resolve(strict=False))
        r = _norm(root.resolve(strict=False))
    except OSError:
        return False
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def fs_targets(tool_name: str, args: dict[str, Any]) -> tuple[str, list[Path], list[Path]]:
    """Return (action, resolved target paths, scope folders for session-allow).

    Scope folders are the folders that "allow this action inside this folder"
    would cover:
      * LIST_DIR       -> the listed folder itself
      * READ_FILE      -> the file's parent folder
      * CREATE_FOLDER  -> the new folder's parent
      * WRITE_FILE     -> the file's parent folder
      * MOVE           -> both the source and destination parent folders
      * DELETE         -> [] (never auto-allowed)
    """
    action = FS_TOOL_ACTIONS[tool_name]
    if tool_name == "list_dir":
        p = resolve_path(args.get("path") or "")
        return action, [p], [p]
    if tool_name == "read_text_file":
        p = resolve_path(args.get("path") or "")
        return action, [p], [p.parent]
    if tool_name == "create_folder":
        p = resolve_path(args.get("folder_path") or "")
        return action, [p], [p.parent]
    if tool_name == "write_text_file":
        p = resolve_path(args.get("file_path") or "")
        return action, [p], [p.parent]
    if tool_name == "move_or_rename":
        src = resolve_path(args.get("src_path") or "")
        dst = resolve_path(args.get("dst_path") or "")
        return action, [src, dst], [src.parent, dst.parent]
    if tool_name == "delete_path":
        p = resolve_path(args.get("target_path") or "")
        return action, [p], []
    raise ValueError(f"Unknown filesystem tool: {tool_name}")


def common_scope_folder(action: str, scope_folders: Sequence[Path]) -> Path | None:
    """The single folder a session allow-rule would cover, or None if impossible."""
    if action == "DELETE" or not scope_folders:
        return None
    try:
        folder = Path(os.path.commonpath([str(p) for p in scope_folders]))
    except ValueError:  # e.g. src and dst on different drives
        return None
    try:
        return folder.resolve(strict=False)
    except OSError:
        return folder


# --------------------------------------------------------------------------- #
# Protected / sensitive path detection (for delete warnings + hard blocks)
# --------------------------------------------------------------------------- #
def _system_drive() -> Path:
    return Path(os.environ.get("SystemDrive", "C:") + "\\")


def _critical_roots() -> list[Path]:
    """System locations that must never be deleted (nor anything inside them)."""
    home = Path.home()
    system_drive = _system_drive()
    candidates = [
        home / "AppData",
        system_drive / "Windows",
        system_drive / "Program Files",
        system_drive / "Program Files (x86)",
        system_drive / "ProgramData",
        system_drive / "$Recycle.Bin",
        system_drive / "System Volume Information",
        system_drive / "Recovery",
        system_drive / "Boot",
        system_drive / "EFI",
        Path(os.environ.get("SystemRoot", str(system_drive / "Windows"))),
    ]
    roots: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=False)
        except OSError:
            continue
        key = _norm(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def _drive_roots() -> list[Path]:
    roots: list[Path] = []
    listdrives = getattr(os, "listdrives", None)
    drives: list[str] = []
    if callable(listdrives):
        try:
            drives = list(listdrives())
        except OSError:
            drives = []
    for drive in drives:
        try:
            roots.append(Path(drive).resolve(strict=False))
        except OSError:
            continue
    return roots


def protected_delete_reason(path: Path) -> str | None:
    """Reason deletion of ``path`` is hard-blocked, or None if it may proceed."""
    try:
        p = path.resolve(strict=False)
    except OSError:
        p = path
    for drive in _drive_roots():
        if _norm(p) == _norm(drive):
            return "drive root"
    home = Path.home().resolve(strict=False)
    users_dir = _system_drive() / "Users"
    if _norm(p) == _norm(home):
        return "user home folder"
    if _norm(p) == _norm(users_dir):
        return "Users folder"
    for root in _critical_roots():
        if _is_within(p, root):
            return f"protected system location {root}"
    return None


def is_sensitive_path(path: Path) -> bool:
    return protected_delete_reason(path) is not None


# --------------------------------------------------------------------------- #
# Session allowlist (in memory only; reset when the CLI process exits)
# --------------------------------------------------------------------------- #
class SessionAllowlist:
    """Rules from the user's [a] choice: (action, folder) for this CLI session only.

    Stored strictly in memory - never written to disk, never persisted in the
    LangGraph checkpoint - and DELETE is never allowed.
    """

    def __init__(self) -> None:
        self._rules: dict[str, list[Path]] = {}

    def allow(self, action: str, folder: Path) -> None:
        if action == "DELETE":
            return
        resolved = folder.expanduser().resolve(strict=False)
        rules = self._rules.setdefault(action, [])
        if not any(_norm(r) == _norm(resolved) for r in rules):
            rules.append(resolved)

    def is_allowed(self, action: str, folders: Sequence[Path]) -> bool:
        if action == "DELETE" or not folders:
            return False
        rules = self._rules.get(action) or []
        return any(all(_is_within(f, rule) for f in folders) for rule in rules)

    def snapshot(self) -> dict[str, list[str]]:
        return {action: [str(p) for p in folders] for action, folders in self._rules.items()}

    def clear(self) -> None:
        self._rules.clear()


SESSION_ALLOWLIST = SessionAllowlist()


# --------------------------------------------------------------------------- #
# Audit log (.neutron/fs_audit.log, JSONL, append-only, gitignored)
# --------------------------------------------------------------------------- #
def append_fs_audit(
    *,
    action: str,
    paths: Sequence[Path | str],
    decision: str,
    status: str,
    tool: str | None = None,
    thread_id: str | None = None,
    detail: str | None = None,
) -> None:
    """Append one permission/execution decision line. Never raises."""
    path_list = [str(p) for p in paths]
    entry: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "action": action,
        "path": path_list[0] if path_list else None,
        "paths": path_list,
        "decision": decision,
        "status": status,
        "tool": tool,
        "thread_id": thread_id,
    }
    if detail:
        entry["detail"] = detail if len(detail) <= 500 else detail[:499] + "…"
    try:
        AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except Exception:  # pragma: no cover - audit must never break the agent
        logger.exception("Failed to append filesystem audit entry")


# --------------------------------------------------------------------------- #
# Preview / warning builders for the permission prompt
# --------------------------------------------------------------------------- #
def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num} B"


def _looks_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\x00" in fh.read(4096)
    except OSError:
        return False


def _numbered_preview(lines: list[str], limit: int = 10) -> str:
    if not lines:
        return "  (empty file)"
    out = [f"  {i:>3} │ {_clip(line, 200)}" for i, line in enumerate(lines[:limit], start=1)]
    if len(lines) > limit:
        out.append(f"  … {len(lines) - limit} more line(s)")
    return "\n".join(out)


def _preview_list_dir(p: Path, warnings: list[str]) -> str:
    lines: list[str] = []
    if not p.exists():
        warnings.append("Folder does not exist.")
    elif not p.is_dir():
        warnings.append("Target is a file, not a folder.")
    else:
        try:
            count = sum(1 for _ in p.iterdir())
            lines.append(f"Items:  {count}")
        except PermissionError:
            warnings.append("Permission denied while reading this folder.")
    return "\n".join(lines)


def _preview_read(p: Path, args: dict[str, Any], warnings: list[str]) -> str:
    try:
        max_chars = int(args.get("max_chars") or 8000)
    except (TypeError, ValueError):
        max_chars = 8000
    lines: list[str] = []
    if not p.exists():
        warnings.append("File does not exist.")
        return "\n".join(lines)
    if p.is_dir():
        warnings.append("Target is a folder, not a file — read will fail.")
        return "\n".join(lines)
    try:
        size = p.stat().st_size
        lines.append(f"Size:   {_human_size(size)}")
        if size > max_chars * 4:
            warnings.append(f"Large file — only the first {max_chars:,} characters will be returned.")
        if _looks_binary(p):
            warnings.append("File appears to be binary — returned text will be garbled.")
    except OSError as exc:
        warnings.append(f"Could not inspect file: {exc}")
    lines.append(f"Limit:  {max_chars:,} characters")
    return "\n".join(lines)


def _preview_create_folder(p: Path, warnings: list[str]) -> str:
    if p.exists():
        if p.is_dir():
            warnings.append("Folder already exists — nothing will change.")
            status = "already exists"
        else:
            warnings.append("A file with this name already exists — creation will fail.")
            status = "exists as a FILE — creation will fail"
    else:
        status = "will be created (missing parent folders included)"
    return f"Status: {status}"


def _preview_write(p: Path, args: dict[str, Any], warnings: list[str]) -> str:
    content = str(args.get("content") or "")
    overwrite = bool(args.get("overwrite"))
    new_lines = content.splitlines()
    header = f"Content: {len(new_lines)} line(s), {len(content):,} char(s)"

    if p.exists() and p.is_dir():
        warnings.append("Target is a folder — write will fail.")
        return header

    if p.exists() and p.is_file():
        if not overwrite:
            warnings.append("File already exists and overwrite=False — the write will be refused.")
            return header + "\n\nProposed content (first 10 lines):\n" + _numbered_preview(new_lines)
        warnings.append("File already exists and will be OVERWRITTEN.")
        try:
            old = p.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            warnings.append(f"Could not read existing file for diff: {exc}")
            return header + "\n\nNew content (first 10 lines):\n" + _numbered_preview(new_lines)
        if old == content:
            return header + "\n\nExisting file already has this exact content (no changes)."
        diff = list(
            difflib.unified_diff(
                old.splitlines(), new_lines, fromfile="existing", tofile="new", n=2, lineterm=""
            )
        )
        shown = [_clip(line, 200) for line in diff[:20]]
        more = f"\n… diff truncated ({len(diff)} lines total)" if len(diff) > 20 else ""
        return header + "\n\nDiff (existing → new):\n" + "\n".join(shown) + more

    return header + "\n\nNew file. First 10 lines:\n" + _numbered_preview(new_lines)


def _preview_move(src: Path, dst: Path, warnings: list[str]) -> str:
    if not src.exists():
        warnings.append("Source does not exist — move will fail.")
    if dst.exists():
        warnings.append("Destination already exists — move will be refused.")
    if not dst.parent.exists():
        warnings.append("Destination folder does not exist — move will fail.")
    return f"(source → destination shown above)"


def _preview_delete(p: Path, warnings: list[str]) -> str:
    reason = protected_delete_reason(p)
    lines: list[str] = []
    if not p.exists():
        warnings.append("Path does not exist — nothing to delete.")
        lines.append("Type:   does not exist")
    elif p.is_dir():
        try:
            count = sum(1 for _ in p.iterdir())
        except PermissionError:
            count = None
        if count is None:
            lines.append("Type:   FOLDER — non-empty (contents could not be inspected)")
            warnings.append("Deleting a FOLDER removes it and everything inside it.")
        elif count > 0:
            lines.append(f"Type:   FOLDER — non-empty ({count} item(s) directly inside)")
            warnings.append(
                f"Deleting a NON-EMPTY folder permanently removes it and all {count} item(s) inside it."
            )
        else:
            lines.append("Type:   FOLDER — empty")
    else:
        try:
            size = p.stat().st_size
        except OSError:
            size = None
        lines.append(f"Type:   FILE ({_human_size(size)})" if size is not None else "Type:   FILE")

    warnings.append("Permanent deletion — this cannot be undone.")
    if reason:
        warnings.append(f"PROTECTED PATH ({reason}) — Neutron will refuse to delete this even if approved.")
    elif is_sensitive_path(p):
        warnings.append("Sensitive system location — double-check this target.")
    return "\n".join(lines)


def build_fs_permission_payload(
    *, tool: str, args: dict[str, Any], tool_call_id: str = ""
) -> dict[str, Any]:
    """Build the interrupt payload shown in the permission gate for one FS tool call."""
    action = FS_TOOL_ACTIONS.get(tool, tool.upper())
    edit_fields = list(_EDIT_FIELDS.get(tool, []))

    try:
        action, paths, scope_folders = fs_targets(tool, args)
        scope_folder = common_scope_folder(action, scope_folders)
    except Exception as exc:
        raw = [str(args.get(field, "")) for field in edit_fields if args.get(field)]
        return {
            "type": "fs_permission",
            "tool_call_id": tool_call_id,
            "tool": tool,
            "action": action,
            "paths": raw,
            "path_labels": list(_PATH_LABELS.get(tool, ["Target"] * max(len(raw), 1))),
            "preview": f"Unresolved target: {', '.join(raw) or '(missing)'}",
            "warnings": [f"Could not resolve path: {exc}"],
            "scope_folder": None,
            "can_allow_session": False,
            "edit_fields": edit_fields,
            "tool_args": dict(args),
            "instructions": "y=allow once; e=edit path / abort; n=deny",
        }

    warnings: list[str] = []
    if tool == "list_dir":
        preview = _preview_list_dir(paths[0], warnings)
    elif tool == "read_text_file":
        preview = _preview_read(paths[0], args, warnings)
    elif tool == "create_folder":
        preview = _preview_create_folder(paths[0], warnings)
    elif tool == "write_text_file":
        preview = _preview_write(paths[0], args, warnings)
    elif tool == "move_or_rename":
        preview = _preview_move(paths[0], paths[1], warnings)
    elif tool == "delete_path":
        preview = _preview_delete(paths[0], warnings)
    else:
        preview = "\n".join(str(p) for p in paths)

    can_allow_session = action != "DELETE" and scope_folder is not None
    instructions = (
        "y=allow once; a=allow this action inside the scope folder for this CLI session; "
        "e=edit target path or abort; n=deny"
        if can_allow_session
        else "y=allow once; e=edit target path or abort; n=deny"
    )

    return {
        "type": "fs_permission",
        "tool_call_id": tool_call_id,
        "tool": tool,
        "action": action,
        "paths": [str(p) for p in paths],
        "path_labels": list(_PATH_LABELS.get(tool, ["Target"] * len(paths))),
        "preview": preview,
        "warnings": warnings,
        "scope_folder": str(scope_folder) if scope_folder is not None else None,
        "can_allow_session": can_allow_session,
        "edit_fields": edit_fields,
        "tool_args": dict(args),
        "instructions": instructions,
    }
