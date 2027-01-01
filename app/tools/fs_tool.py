"""Filesystem tools — full-device access behind an interactive permission gate.

There is NO directory allowlist: any valid path on the machine may be targeted.
Every tool in this module is intercepted by the approval node in
``app/agent/graph.py`` and pauses for the user's explicit decision before the
function body ever runs (see ``FS_TOOL_ACTIONS`` in ``app/tools/fs_permissions.py``).

Each tool also enforces its own structural safety rules (e.g. refusing to
overwrite unless ``overwrite=True``, refusing to delete protected system
locations) as defense in depth, even if called directly.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from app.tools.fs_permissions import protected_delete_reason, resolve_path
from app.tools.schemas import (
    CreateFolderArgs,
    DeletePathArgs,
    ListDirArgs,
    MoveOrRenameArgs,
    ReadTextFileArgs,
    WriteTextFileArgs,
)

_MAX_LIST_ENTRIES = 300


def _human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num} B"


@tool(args_schema=ListDirArgs)
def list_dir(path: str) -> str:
    """List the files and folders inside any folder on the user's machine.

    Returns each entry's type (folder/file), name, and size. The user is asked
    to approve the resolved folder path before this runs; if denied, returns
    "Permission denied by user." — do NOT retry without asking the user first.
    """
    target = resolve_path(path)
    if not target.exists():
        return json.dumps({"ok": False, "path": str(target), "error": "Path does not exist."})
    if not target.is_dir():
        return json.dumps({"ok": False, "path": str(target), "error": "Path is not a folder."})

    entries: list[dict[str, Any]] = []
    try:
        children = list(target.iterdir())
    except PermissionError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Permission denied: {exc}"})

    children.sort(key=lambda c: (not _safe_is_dir(c), c.name.lower()))
    for child in children[:_MAX_LIST_ENTRIES]:
        try:
            is_dir = child.is_dir()
            size = None if is_dir else child.stat().st_size
        except OSError:
            is_dir, size = False, None
        entry: dict[str, Any] = {"name": child.name, "type": "folder" if is_dir else "file"}
        if size is not None:
            entry["size"] = _human_size(size)
        entries.append(entry)

    result: dict[str, Any] = {
        "ok": True,
        "path": str(target),
        "count": len(children),
        "entries": entries,
    }
    if len(children) > _MAX_LIST_ENTRIES:
        result["truncated"] = f"Showing first {_MAX_LIST_ENTRIES} of {len(children)} entries."
    return json.dumps(result, ensure_ascii=False)


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


@tool(args_schema=ReadTextFileArgs)
def read_text_file(path: str, max_chars: int = 8000) -> str:
    """Read a UTF-8 text file from anywhere on the user's machine.

    Returns up to ``max_chars`` characters (default 8000) and flags when the
    file was truncated. The user is asked to approve the resolved file path
    before this runs; if denied, returns "Permission denied by user." — do NOT
    retry without asking the user first.
    """
    target = resolve_path(path)
    if not target.exists():
        return json.dumps({"ok": False, "path": str(target), "error": "File does not exist."})
    if target.is_dir():
        return json.dumps({"ok": False, "path": str(target), "error": "Path is a folder, not a file."})

    try:
        raw = target.read_bytes()
    except PermissionError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Permission denied: {exc}"})
    except OSError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Could not read file: {exc}"})

    if b"\x00" in raw[:4096]:
        return json.dumps(
            {
                "ok": False,
                "path": str(target),
                "error": "File appears to be binary (not a UTF-8 text file).",
            }
        )

    text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars
    content = text[:max_chars]
    return json.dumps(
        {
            "ok": True,
            "path": str(target),
            "chars": len(content),
            "total_chars": len(text),
            "truncated": truncated,
            "content": content,
        },
        ensure_ascii=False,
    )


@tool(args_schema=CreateFolderArgs)
def create_folder(folder_path: str) -> str:
    """Create a folder (including missing parent folders) anywhere on the machine.

    The user is asked to approve the resolved folder path before this runs; if
    denied, returns "Permission denied by user." — do NOT retry without asking
    the user first.
    """
    target = resolve_path(folder_path)
    if target.exists():
        if target.is_dir():
            return json.dumps(
                {"ok": True, "path": str(target), "status": "already_exists", "message": "Folder already exists."}
            )
        return json.dumps(
            {"ok": False, "path": str(target), "error": "A file with this name already exists."}
        )
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Could not create folder: {exc}"})
    return json.dumps({"ok": True, "path": str(target), "status": "created", "message": "Folder created."})


@tool(args_schema=WriteTextFileArgs)
def write_text_file(file_path: str, content: str, overwrite: bool = False) -> str:
    """Create or overwrite a UTF-8 text file anywhere on the machine.

    Set ``overwrite=True`` only when the user explicitly wants an existing file
    replaced (the permission prompt shows a diff). Parent folders must exist.
    The user is asked to approve the resolved path and content preview before
    this runs; if denied, returns "Permission denied by user." — do NOT retry
    without asking the user first.
    """
    target = resolve_path(file_path)
    if target.exists():
        if target.is_dir():
            return json.dumps({"ok": False, "path": str(target), "error": "Path is a folder, not a file."})
        if not overwrite:
            return json.dumps(
                {
                    "ok": False,
                    "path": str(target),
                    "error": "File already exists. Set overwrite=true only if the user wants to replace it.",
                }
            )
        status = "overwritten"
    else:
        if not target.parent.exists():
            return json.dumps(
                {"ok": False, "path": str(target), "error": f"Parent folder does not exist: {target.parent}"}
            )
        status = "created"

    try:
        target.write_text(content, encoding="utf-8", newline="")
    except OSError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Could not write file: {exc}"})
    return json.dumps(
        {
            "ok": True,
            "path": str(target),
            "status": status,
            "chars": len(content),
            "lines": len(content.splitlines()),
            "message": f"File {status}.",
        }
    )


@tool(args_schema=MoveOrRenameArgs)
def move_or_rename(src_path: str, dst_path: str) -> str:
    """Move or rename a file or folder (same operation) anywhere on the machine.

    The destination must not already exist. The user is asked to approve both
    resolved paths before this runs; if denied, returns "Permission denied by
    user." — do NOT retry without asking the user first.
    """
    src = resolve_path(src_path)
    dst = resolve_path(dst_path)
    if not src.exists():
        return json.dumps({"ok": False, "src": str(src), "dst": str(dst), "error": "Source does not exist."})
    if dst.exists():
        return json.dumps({"ok": False, "src": str(src), "dst": str(dst), "error": "Destination already exists."})
    if not dst.parent.exists():
        return json.dumps(
            {"ok": False, "src": str(src), "dst": str(dst), "error": "Destination folder does not exist."}
        )
    if src.is_dir() and src.resolve() in dst.parents:
        return json.dumps(
            {"ok": False, "src": str(src), "dst": str(dst), "error": "Cannot move a folder into itself."}
        )
    try:
        shutil.move(str(src), str(dst))
    except OSError as exc:
        return json.dumps({"ok": False, "src": str(src), "dst": str(dst), "error": f"Could not move: {exc}"})
    return json.dumps({"ok": True, "src": str(src), "dst": str(dst), "status": "moved", "message": "Moved."})


@tool(args_schema=DeletePathArgs)
def delete_path(target_path: str) -> str:
    """Permanently delete a file or folder (folders are deleted recursively).

    The permission prompt warns when the folder is non-empty or the path is a
    sensitive system location, and protected system locations are always
    refused. The user is asked to approve before this runs; if denied, returns
    "Permission denied by user." — do NOT retry without asking the user first.
    """
    target = resolve_path(target_path)
    reason = protected_delete_reason(target)
    if reason:
        return json.dumps(
            {
                "ok": False,
                "path": str(target),
                "error": f"Refused: {reason} is protected and cannot be deleted.",
            }
        )
    if not target.exists():
        return json.dumps({"ok": False, "path": str(target), "error": "Path does not exist."})

    try:
        if target.is_dir():
            shutil.rmtree(target)
            kind = "folder"
        else:
            target.unlink()
            kind = "file"
    except OSError as exc:
        return json.dumps({"ok": False, "path": str(target), "error": f"Could not delete: {exc}"})
    return json.dumps({"ok": True, "path": str(target), "status": "deleted", "kind": kind, "message": f"Deleted {kind}."})
