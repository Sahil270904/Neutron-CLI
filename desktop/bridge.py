"""Backend bridge for the Neutron desktop app (exposed to JavaScript via pywebview).

Modeled on the CLI ``run_until_pause`` loop: a daemon worker thread streams
``iter_turn`` events into a queue that the frontend drains with ``poll()``.
Approval prompts block the worker on a ``Future`` until the dialog calls one
of the ``decide_*`` methods, and those methods build the *exact same* resume
dicts the classic CLI prompts return (see ``desktop/decisions.py``).

The desktop app keeps its own conversation state:
  * chats live in ``.neutron/desktop_chats.json`` (per-chat transcripts);
  * every chat uses a ``desktop-*`` thread id, never the CLI's ``"main"`` /
    ``"cli-*"`` ids, so the desktop app and the CLI never share a LangGraph
    checkpoint or interfere with each other's pending turn.
"""

from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import queue
import threading
import time
import uuid
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import bcrypt
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from sqlalchemy import select

from app import __version__
from app.agent.runner import iter_turn
from app.config import PROJECT_ROOT, Settings, get_settings
from app.db.init_db import init_database
from app.db.models import User
from app.db.session import session_scope
from app.tools.fs_permissions import SESSION_ALLOWLIST
from desktop import decisions as D

COMMANDS: list[tuple[str, str]] = [
    ("/new", "Start a new chat"),
    ("/help", "Show commands, keys and examples"),
    ("/clear", "Clear the transcript on screen (memory unchanged)"),
    ("/sidebar", "Show or hide the session panel"),
    ("/keys", "Show keyboard shortcuts"),
    ("/exit", "Quit Neutron"),
]
_COMMAND_NAMES = {cmd for cmd, _ in COMMANDS} | {"/quit"}

HELP_TEXT = """\
COMMANDS
  /new       start a new chat
  /help      show this help
  /clear     clear the transcript on screen (chat memory is unchanged)
  /sidebar   show or hide the session panel
  /keys      jump to the keyboard shortcuts
  /exit      quit Neutron   (/quit works too)

KEYS
  Enter            send the message
  Shift+Enter      new line (Ctrl+J also works)
  ↑ / ↓            browse earlier prompts
  /                open the command palette
  Ctrl+N           new chat
  Ctrl+B           toggle the chat list
  Ctrl+O           toggle the session panel
  Ctrl+Q           quit
  Esc              close menus and cancel approval dialogs

HOW APPROVALS WORK
  Anything that writes or deletes files, sends email, runs code or commands,
  or controls the browser pauses and asks you first. DESTRUCTIVE commands
  need the confirmation word typed exactly; hard-blocked ones cannot be
  approved at all. Denials and cancellations are passed back to Neutron.
"""

_HISTORY_FILE = PROJECT_ROOT / ".neutron" / "desktop_history.json"
_CHATS_FILE = PROJECT_ROOT / ".neutron" / "desktop_chats.json"
_HISTORY_LIMIT = 100
_CHATS_LIMIT = 100
_TRANSCRIPT_LIMIT = 800
_DEFAULT_TITLE = "New chat"
_TITLE_MAX = 80
_AUTO_TITLE_MAX = 48


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _load_history() -> list[str]:
    try:
        data = json.loads(_HISTORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(item) for item in data if isinstance(item, str)][-_HISTORY_LIMIT:]
    except Exception:
        pass
    return []


def _save_history(history: list[str]) -> None:
    try:
        _HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        _HISTORY_FILE.write_text(
            json.dumps(history[-_HISTORY_LIMIT:], ensure_ascii=False, indent=0),
            encoding="utf-8",
        )
    except Exception:
        pass


def _atomic_write_json(path: Path, data: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def _auto_title(text: str) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return _DEFAULT_TITLE
    if len(clean) > _AUTO_TITLE_MAX:
        clean = clean[: _AUTO_TITLE_MAX - 1].rstrip() + "…"
    return clean


def _clean_title(title: str) -> str:
    clean = " ".join(str(title or "").split())[:_TITLE_MAX].strip()
    return clean or _DEFAULT_TITLE


def _new_chat_id() -> str:
    return f"desktop-{uuid.uuid4().hex[:12]}"


def _new_chat() -> dict[str, Any]:
    stamp = _now()
    return {
        "id": _new_chat_id(),
        "title": _DEFAULT_TITLE,
        "created_at": stamp,
        "updated_at": stamp,
        "transcript": [],
    }


def _normalize_chat(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    chat_id = raw.get("id")
    if not isinstance(chat_id, str) or not chat_id.startswith("desktop-"):
        return None
    transcript = raw.get("transcript")
    entries: list[dict[str, Any]] = []
    if isinstance(transcript, list):
        for item in transcript:
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            # A tool card still marked "running" never finished before the app closed.
            if entry.get("role") == "tool" and entry.get("status") == "running":
                entry["status"] = "error"
                if not entry.get("content"):
                    entry["content"] = "Interrupted before this tool finished."
            entries.append(entry)
    entries = entries[-_TRANSCRIPT_LIMIT:]
    stamp = str(raw.get("updated_at") or raw.get("created_at") or _now())
    return {
        "id": chat_id,
        "title": _clean_title(str(raw.get("title") or _DEFAULT_TITLE)),
        "created_at": str(raw.get("created_at") or stamp),
        "updated_at": stamp,
        "transcript": entries,
    }


def friendly_error_lines(exc: BaseException) -> list[str]:
    """Same plain-language diagnosis the classic CLI prints (``_print_error``)."""
    text = str(exc)
    low = text.lower()
    lines: list[str] = []
    if "401" in text or "unauthorized" in low or "authentication" in low:
        lines.append("LLM authentication failed — check the provider credentials in .env.")
    elif ("127.0.0.1:3456" in text or "localhost:3456" in text) and (
        "refused" in low or "10061" in low or "failed" in low
    ):
        lines.append(
            "LLM proxy not running on 127.0.0.1:3456 — start the local AgentRouter proxy "
            "(scheduled task 'ClaudeAgentRouterProxy' or ~/.claude/agentrouter-proxy/launcher.pyw), then retry."
        )
    elif any(
        k in low
        for k in ("getaddrinfo", "could not translate host name", "connection refused", "connection timed out")
    ):
        lines.append("Database unreachable — check your network connection and DATABASE_URL in .env.")
    elif "content-blocked" in low:
        lines.append(
            "Your LLM gateway (AgentRouter) blocked this message with its content filter, "
            "even after Neutron retried with a rephrased version. It trips on certain short "
            "phrasings (e.g. 'send an email to rahul', while 'Send an email to Rahul about "
            "the launch delay' works). Try rephrasing with a topic."
        )
    lines.append(f"Error: {text}")
    return lines


def _tool_total(settings: Settings) -> int:
    try:
        from app.tools.registry import ALL_TOOLS

        return len(ALL_TOOLS)
    except Exception:
        return 0


def _fallback_deny(payload: dict[str, Any]) -> dict[str, Any]:
    if D.is_fs_like(payload):
        return {"approved": False, "aborted": True, "typed_yes": False}
    return {"approved": False, "feedback": D.EMAIL_ABORT_FEEDBACK}


def _cleanup_session() -> None:
    """Session allowlists are in-memory only; reset on exit. Close browser sessions."""
    SESSION_ALLOWLIST.clear()
    try:
        from app.tools.browser_control.session import get_manager as _browser_manager

        _browser_manager().close_all()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Bridge
# --------------------------------------------------------------------------- #
class DesktopBridge:
    """Public methods (no leading underscore) are callable from JavaScript."""

    def __init__(
        self,
        *,
        graph: Any = None,
        username: str | None = None,
        state_file: Path | str | None = None,
    ) -> None:
        self.settings: Settings = get_settings()
        self._graph = graph
        self._graph_stack: ExitStack | None = None
        self._username = username
        self._logged_in = username is not None or graph is not None
        self._exiting = False
        self._quit_callback: Callable[[], None] | None = None

        # Chat persistence (desktop-owned; never touches CLI checkpoints)
        default_chats = getattr(self.settings, "desktop_chats_path", _CHATS_FILE)
        self._chats_file = Path(state_file) if state_file is not None else Path(default_chats)
        self._chats_lock = threading.RLock()
        self._chats: list[dict[str, Any]] = []
        self._active_id: str = ""
        self._load_chats()
        self._start_fresh_chat_on_boot()

        # Turn state
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._state_lock = threading.Lock()
        self._busy = False
        self._turn_thread: threading.Thread | None = None
        self._turn_chat_id: str | None = None
        self._phase = "idle"
        self._phase_label = ""
        self._phase_started = time.monotonic()

        # Approval state
        self._approval_future: concurrent.futures.Future | None = None
        self._current_payload: dict[str, Any] = {}
        self._original_args: dict[str, Any] = {}
        self._edited_args: dict[str, Any] | None = None

        # Input history
        self._history: list[str] = _load_history()

        self._tools_total = _tool_total(self.settings)

    # -- chat persistence ----------------------------------------------------
    def _load_chats(self) -> None:
        try:
            raw = json.loads(self._chats_file.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        chats: list[dict[str, Any]] = []
        active = ""
        if isinstance(raw, dict):
            active = str(raw.get("active_id") or "")
            for item in raw.get("chats") or []:
                chat = _normalize_chat(item)
                if chat is None:
                    continue
                if any(existing["id"] == chat["id"] for existing in chats):
                    continue
                chats.append(chat)
        self._chats = chats[:_CHATS_LIMIT]
        self._active_id = active if any(c["id"] == active for c in self._chats) else ""

    def _save_chats(self) -> None:
        with self._chats_lock:
            payload = {
                "version": 1,
                "active_id": self._active_id,
                "chats": self._chats[:_CHATS_LIMIT],
            }
            _atomic_write_json(self._chats_file, payload)

    def _start_fresh_chat_on_boot(self) -> dict[str, Any]:
        """Every launch starts on a fresh empty chat; older chats stay in the list.

        An already-saved empty "New chat" is reused (and moved to the top by its
        refreshed timestamp) so repeated launches without any messages do not
        pile up blank chats.
        """
        with self._chats_lock:
            empty = next(
                (
                    chat
                    for chat in self._chats
                    if chat["title"] == _DEFAULT_TITLE and not chat["transcript"]
                ),
                None,
            )
            if empty is not None:
                empty["updated_at"] = _now()
                self._active_id = empty["id"]
                self._save_chats()
                return empty
            chat = _new_chat()
            self._chats.insert(0, chat)
            self._chats = self._chats[:_CHATS_LIMIT]
            self._active_id = chat["id"]
            self._save_chats()
            return chat

    def _ensure_active(self) -> dict[str, Any]:
        with self._chats_lock:
            chat = self._get_chat_locked(self._active_id)
            if chat is not None:
                return chat
            if self._chats:
                newest = max(self._chats, key=lambda c: c["updated_at"])
                self._active_id = newest["id"]
                self._save_chats()
                return newest
            chat = _new_chat()
            self._chats.insert(0, chat)
            self._active_id = chat["id"]
            self._save_chats()
            return chat

    def _get_chat_locked(self, chat_id: str | None) -> dict[str, Any] | None:
        if not chat_id:
            return None
        for chat in self._chats:
            if chat["id"] == chat_id:
                return chat
        return None

    def _active_chat(self) -> dict[str, Any]:
        return self._ensure_active()

    def _summaries(self) -> list[dict[str, Any]]:
        with self._chats_lock:
            ordered = sorted(self._chats, key=lambda c: c["updated_at"], reverse=True)
            return [
                {
                    "id": c["id"],
                    "title": c["title"],
                    "created_at": c["created_at"],
                    "updated_at": c["updated_at"],
                }
                for c in ordered
            ]

    def _public_chat(self, chat: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(chat)

    def _append_entry(self, chat_id: str, entry: dict[str, Any]) -> None:
        with self._chats_lock:
            chat = self._get_chat_locked(chat_id)
            if chat is None:
                return
            transcript = chat["transcript"]
            transcript.append(entry)
            if len(transcript) > _TRANSCRIPT_LIMIT:
                del transcript[: len(transcript) - _TRANSCRIPT_LIMIT]
            chat["updated_at"] = _now()
            self._save_chats()

    def _update_entry(
        self,
        chat_id: str,
        entry_id: str,
        *,
        name: str | None = None,
        **changes: Any,
    ) -> dict[str, Any] | None:
        with self._chats_lock:
            chat = self._get_chat_locked(chat_id)
            if chat is None:
                return None
            target: dict[str, Any] | None = None
            for entry in chat["transcript"]:
                if entry.get("id") == entry_id:
                    target = entry
                    break
            if target is None and name:
                for entry in chat["transcript"]:
                    if (
                        entry.get("role") == "tool"
                        and entry.get("status") == "running"
                        and entry.get("name") == name
                    ):
                        target = entry
                        break
            if target is None and name:
                for entry in chat["transcript"]:
                    if entry.get("role") == "tool" and entry.get("status") == "running":
                        target = entry
                        break
            if target is None:
                return None
            target.update(changes)
            chat["updated_at"] = _now()
            self._save_chats()
            return target

    def _fail_running_tools(self, chat_id: str, reason: str) -> None:
        with self._chats_lock:
            chat = self._get_chat_locked(chat_id)
            if chat is None:
                return
            changed = False
            for entry in chat["transcript"]:
                if entry.get("role") == "tool" and entry.get("status") == "running":
                    entry["status"] = "error"
                    if not entry.get("content"):
                        entry["content"] = reason
                    changed = True
            if changed:
                chat["updated_at"] = _now()
                self._save_chats()

    # -- plumbing ------------------------------------------------------------
    def _emit(self, event: dict[str, Any]) -> None:
        self._events.put(event)

    def _set_phase(self, phase: str, label: str = "") -> None:
        with self._state_lock:
            self._phase = phase
            self._phase_label = label
            self._phase_started = time.monotonic()
        self._emit({"type": "phase", "phase": phase, "label": label})

    def _chats_event(self) -> None:
        self._emit({"type": "chats", "chats": self._summaries(), "active_id": self._active_id})

    def _bootstrap(self) -> dict[str, Any]:
        s = self.settings
        chat = self._active_chat()
        approvals_on = bool(
            getattr(s, "approval_required_email", True)
            or getattr(s, "approval_required_code_exec", True)
            or getattr(s, "approval_required_browser_actions", True)
        )
        return {
            "version": __version__,
            "username": self._username,
            "active_id": chat["id"],
            "active_chat": self._public_chat(chat),
            "chats": self._summaries(),
            "model": s.llm_model,
            "provider": s.llm_provider,
            "approvals_on": approvals_on,
            "email_mode": getattr(s, "email_mode", "dry_run"),
            "tools_total": self._tools_total,
            "commands": [{"cmd": cmd, "desc": desc} for cmd, desc in COMMANDS],
            "help": HELP_TEXT,
            "history": list(self._history),
        }

    # -- login ---------------------------------------------------------------
    @staticmethod
    def _authenticate(secret: str) -> str | None:
        entered = secret.encode("utf-8")
        with session_scope() as session:
            active_users = [
                (user.username, user.secret_hash)
                for user in session.scalars(select(User).where(User.is_active.is_(True)))
            ]
        for username, secret_hash in active_users:
            try:
                if bcrypt.checkpw(entered, secret_hash.encode("utf-8")):
                    return username
            except ValueError:
                continue
        return None

    def login(self, secret: str) -> dict[str, Any]:
        """Invite-only gate (same check as ``cli.require_secret_word``), then open the graph."""
        if self._exiting:
            return {"ok": False, "error": "The app is closing."}
        secret = str(secret or "")
        if not secret:
            return {"ok": False, "error": "Access denied."}
        try:
            init_database()
        except Exception as exc:
            lines = friendly_error_lines(exc)
            lines.append("Could not reach the database. Check your network and DATABASE_URL in .env, then try again.")
            return {"ok": False, "error": "\n".join(lines), "db_error": True}

        if self._logged_in and self._graph is None and self._username:
            # Test/direct attach path: a username was supplied up front.
            return {"ok": True, "username": self._username, "bootstrap": self._bootstrap()}
        if self._graph is None:
            try:
                username = self._authenticate(secret)
            except Exception as exc:
                return {"ok": False, "error": "\n".join(friendly_error_lines(exc))}
            if not username:
                return {"ok": False, "error": "Access denied."}
            self._username = username
            try:
                from app.agent.graph import open_neutron_graph

                stack = ExitStack()
                self._graph = stack.enter_context(open_neutron_graph())
                self._graph_stack = stack
            except Exception as exc:
                return {"ok": False, "error": "\n".join(friendly_error_lines(exc))}
        self._logged_in = True
        return {"ok": True, "username": self._username, "bootstrap": self._bootstrap()}

    # -- polling / chat management -------------------------------------------
    def poll(self) -> list[dict[str, Any]]:
        """Drain queued events for the frontend."""
        out: list[dict[str, Any]] = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except queue.Empty:
                break
        return out

    def list_chats(self) -> dict[str, Any]:
        return {"ok": True, "chats": self._summaries(), "active_id": self._active_id}

    def open_chat(self, chat_id: str) -> dict[str, Any]:
        chat_id = str(chat_id or "")
        with self._chats_lock:
            target = self._get_chat_locked(chat_id)
            if target is None:
                return {"ok": False, "error": "That chat no longer exists."}
            with self._state_lock:
                if self._busy and chat_id != self._active_id:
                    return {"ok": False, "error": "Wait for the current reply to finish before switching chats."}
            if chat_id != self._active_id:
                SESSION_ALLOWLIST.clear()
                self._active_id = chat_id
                self._save_chats()
            return {
                "ok": True,
                "chat": self._public_chat(target),
                "chats": self._summaries(),
                "active_id": self._active_id,
            }

    def new_chat(self, title: str = "") -> dict[str, Any]:
        with self._state_lock:
            if self._busy:
                return {"ok": False, "error": "Wait for the current reply to finish before starting a new chat."}
        chat = _new_chat()
        if str(title or "").strip():
            chat["title"] = _clean_title(title)
        with self._chats_lock:
            self._chats.insert(0, chat)
            if len(self._chats) > _CHATS_LIMIT:
                removed = self._chats[_CHATS_LIMIT:]
                self._chats = self._chats[:_CHATS_LIMIT]
                if any(c["id"] == self._active_id for c in removed):
                    self._active_id = chat["id"]
            self._active_id = chat["id"]
            self._save_chats()
        SESSION_ALLOWLIST.clear()
        self._chats_event()
        return {
            "ok": True,
            "chat": self._public_chat(chat),
            "chats": self._summaries(),
            "active_id": chat["id"],
        }

    def rename_chat(self, chat_id: str, title: str) -> dict[str, Any]:
        chat_id = str(chat_id or "")
        with self._chats_lock:
            chat = self._get_chat_locked(chat_id)
            if chat is None:
                return {"ok": False, "error": "That chat no longer exists."}
            chat["title"] = _clean_title(title)
            chat["updated_at"] = _now()
            self._save_chats()
            result = {
                "ok": True,
                "chat_id": chat_id,
                "title": chat["title"],
                "active_id": self._active_id,
                "chats": self._summaries(),
            }
        self._chats_event()
        return result

    def delete_chat(self, chat_id: str) -> dict[str, Any]:
        chat_id = str(chat_id or "")
        with self._state_lock:
            if self._busy:
                return {"ok": False, "error": "Wait for the current reply to finish before deleting chats."}
        with self._chats_lock:
            chat = self._get_chat_locked(chat_id)
            if chat is None:
                return {"ok": False, "error": "That chat no longer exists."}
            self._chats = [c for c in self._chats if c["id"] != chat_id]
            was_active = chat_id == self._active_id
            if was_active:
                SESSION_ALLOWLIST.clear()
                self._active_id = ""
                self._ensure_active()
                if not self._chats:
                    fresh = _new_chat()
                    self._chats.insert(0, fresh)
                    self._active_id = fresh["id"]
                    self._save_chats()
            active = self._active_chat()
            self._save_chats()
            result = {
                "ok": True,
                "deleted": chat_id,
                "active_id": self._active_id,
                "chat": self._public_chat(active),
                "chats": self._summaries(),
            }
        self._chats_event()
        return result

    def clear_transcript(self, chat_id: str | None = None) -> dict[str, Any]:
        """Clear the on-screen transcript for a chat; LangGraph memory is unchanged."""
        with self._state_lock:
            if self._busy:
                return {"ok": False, "error": "Wait for the current reply to finish before clearing."}
        with self._chats_lock:
            target_id = str(chat_id or self._active_id)
            chat = self._get_chat_locked(target_id)
            if chat is None:
                return {"ok": False, "error": "That chat no longer exists."}
            chat["transcript"] = []
            chat["updated_at"] = _now()
            self._save_chats()
            result = {
                "ok": True,
                "chat": self._public_chat(chat),
                "active_id": self._active_id,
                "chats": self._summaries(),
            }
        self._chats_event()
        return result

    def send(self, text: str) -> dict[str, Any]:
        text = str(text or "").strip()
        if not text or self._exiting:
            return {"ok": False}
        with self._state_lock:
            if self._busy or self._graph is None:
                return {"ok": False, "error": "Neutron is not ready."}
            self._busy = True
        with self._chats_lock:
            chat = self._active_chat()
            chat_id = chat["id"]
            self._turn_chat_id = chat_id
            transcript = chat["transcript"]
            has_user_message = any(e.get("role") == "user" for e in transcript)
            transcript.append({"role": "user", "text": text})
            self._remember_history(text)
            titled = False
            if not has_user_message and chat["title"] == _DEFAULT_TITLE:
                new_title = _auto_title(text)
                if new_title != chat["title"]:
                    chat["title"] = new_title
                    titled = True
            chat["updated_at"] = _now()
            self._save_chats()
            title = chat["title"]
        if titled:
            self._chats_event()
        self._set_phase("thinking", "Thinking")
        self._turn_thread = threading.Thread(
            target=self._turn_worker,
            args=(text, chat_id, self._graph),
            name="neutron-desktop-turn",
            daemon=True,
        )
        self._turn_thread.start()
        return {"ok": True, "chat_id": chat_id, "title": title}

    def open_url(self, url: str) -> dict[str, Any]:
        """Open an http(s) link from a reply in the system browser."""
        import webbrowser

        url = str(url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False}
        try:
            webbrowser.open(url)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def quit(self) -> None:
        """Close the window (called for /exit, /quit or Ctrl+Q)."""
        self.shutdown()
        cb = self._quit_callback
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def shutdown(self) -> None:
        """Tear down a live session: drop pending approval, reset allowlists, close pools."""
        if self._exiting:
            return
        self._exiting = True
        fut = self._approval_future
        if fut is not None and not fut.done():
            try:
                fut.set_result(None)
            except Exception:
                pass
        if self._turn_chat_id:
            self._fail_running_tools(self._turn_chat_id, "Interrupted — the app was closed.")
        self._save_chats()
        _save_history(self._history)
        _cleanup_session()
        if self._graph_stack is not None:
            try:
                self._graph_stack.close()
            except Exception:
                pass
            self._graph_stack = None

    # -- history -------------------------------------------------------------
    def _remember_history(self, text: str) -> None:
        if not text:
            return
        if not self._history or self._history[-1] != text:
            self._history.append(text)
            del self._history[:-_HISTORY_LIMIT]
            _save_history(self._history)

    # -- turn lifecycle ------------------------------------------------------
    def _commit_stream(self, chat_id: str, text: str, role: str) -> str:
        """Persist streamed text as a finished transcript entry and notify the UI."""
        clean = text.strip()
        self._append_entry(chat_id, {"role": role, "text": clean})
        self._emit({"type": "stream_commit", "role": role, "text": clean})
        return ""

    def _turn_worker(self, text: str, chat_id: str, graph: Any) -> None:
        """Background thread: same approval loop as ``cli.run_until_pause``."""
        stream_text = ""
        try:
            graph_input: Any = {"messages": [HumanMessage(content=text)]}
            while True:
                pending = None
                final = None
                try:
                    for event in iter_turn(graph, chat_id, graph_input, stream_tokens=True):
                        if self._exiting:
                            return
                        etype = event.get("type")
                        if etype == "token":
                            piece = str(event.get("text") or "")
                            if piece:
                                stream_text += piece
                                self._emit({"type": "token", "text": piece})
                        elif etype == "node":
                            node = event.get("node")
                            data = event.get("data") or {}
                            skip_note = False
                            if node == "agent":
                                calls = data.get("tool_calls") or []
                                if calls and stream_text.strip():
                                    stream_text = self._commit_stream(chat_id, stream_text, "agent_note")
                                    skip_note = True
                                elif calls:
                                    stream_text = ""
                            self._handle_node_event(chat_id, node, data, skip_note=skip_note)
                        elif etype == "interrupt":
                            pending = event.get("payload")
                        elif etype == "final":
                            final = str(event.get("reply") or "")
                except Exception as exc:  # keep the session alive on transient errors
                    if stream_text.strip():
                        stream_text = self._commit_stream(chat_id, stream_text, "assistant")
                    self._fail_running_tools(chat_id, "Tool stopped because the turn failed.")
                    lines = friendly_error_lines(exc)
                    self._append_entry(chat_id, {"role": "error", "lines": lines})
                    self._emit({"type": "error", "lines": lines})
                    return

                if pending is not None:
                    if stream_text.strip():
                        stream_text = self._commit_stream(chat_id, stream_text, "assistant")
                    decision = self._ask_user(pending)
                    if self._exiting:
                        return
                    if decision is None:
                        decision = _fallback_deny(pending)
                    graph_input = Command(resume=decision)
                    continue

                streamed = bool(stream_text.strip())
                reply = final or ""
                if reply:
                    self._append_entry(chat_id, {"role": "assistant", "text": reply})
                    self._emit({"type": "final", "reply": reply, "streamed": streamed})
                elif streamed:
                    reply = stream_text.strip()
                    self._append_entry(chat_id, {"role": "assistant", "text": reply})
                    self._emit({"type": "final", "reply": reply, "streamed": True})
                self._fail_running_tools(chat_id, "Tool result was not recorded.")
                return
        except Exception as exc:  # last-resort guard so the UI never stays busy
            try:
                lines = friendly_error_lines(exc)
                self._append_entry(chat_id, {"role": "error", "lines": lines})
                self._emit({"type": "error", "lines": lines})
            except Exception:
                pass
        finally:
            if not self._exiting:
                self._finish_turn()

    def _finish_turn(self) -> None:
        if self._exiting:
            return
        with self._state_lock:
            self._busy = False
            self._turn_chat_id = None
        self._set_phase("idle")
        self._emit({"type": "turn_done"})

    def _handle_node_event(
        self,
        chat_id: str,
        node: str | None,
        data: dict[str, Any],
        *,
        skip_note: bool = False,
    ) -> None:
        if self._exiting:
            return
        if node == "agent":
            calls = data.get("tool_calls") or []
            content = str(data.get("content") or "").strip()
            if content and calls and not skip_note:
                self._append_entry(chat_id, {"role": "agent_note", "text": content})
                self._emit({"type": "agent_note", "text": content})
            for tc in calls:
                name = str(tc.get("name") or "tool")
                raw_args = tc.get("args") or {}
                args = raw_args if isinstance(raw_args, dict) else {"args": raw_args}
                entry_id = f"t{uuid.uuid4().hex[:8]}"
                self._append_entry(
                    chat_id,
                    {
                        "role": "tool",
                        "id": entry_id,
                        "name": name,
                        "args": copy.deepcopy(args),
                        "status": "running",
                        "content": "",
                    },
                )
                self._emit({"type": "tool_start", "id": entry_id, "name": name, "args": args})
            if calls:
                names = [str(tc.get("name") or "tool") for tc in calls]
                label = f"Running {names[0]}" if len(names) == 1 else f"Running {len(names)} tools"
                self._set_phase("tools", label)
        elif node == "tools":
            for result in data.get("results") or []:
                name = str(result.get("name") or "tool")
                raw_status = str(result.get("status") or "success").lower()
                status = "error" if raw_status in ("error", "failed", "failure") else "ok"
                content = str(result.get("content") or "")
                entry = self._update_entry(
                    chat_id,
                    "",
                    name=name,
                    status=status,
                    content=content,
                )
                entry_id = entry.get("id") if entry else None
                self._emit({
                    "type": "tool_result",
                    "id": entry_id,
                    "name": name,
                    "tool_call_id": result.get("tool_call_id"),
                    "status": status,
                    "content": content,
                })
            if self._phase != "approval":
                self._set_phase("thinking", "Thinking")
        # node == "approval" only records decisions; the dialog already reported it.

    # -- approval gate -------------------------------------------------------
    def _ask_user(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Worker thread: hand the prompt to the frontend and block until answered."""
        if self._exiting:
            return None
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._approval_future = fut
        self._current_payload = dict(payload) if isinstance(payload, dict) else {}
        self._original_args = dict(self._current_payload.get("tool_args") or {})
        self._edited_args = None
        self._set_phase("approval", "Waiting for your approval")
        self._emit({
            "type": "approval",
            "payload": self._current_payload,
            "kind": D.classify(self._current_payload),
        })
        try:
            result = fut.result()
        except Exception:
            result = None
        finally:
            self._approval_future = None
        if result is None or not isinstance(result, dict):
            if self._exiting:
                return None
            result = _fallback_deny(self._current_payload)
        return result

    def _no_pending(self) -> dict[str, Any]:
        return {"ok": False, "error": "No approval is pending."}

    def _resolve(self, decision: dict[str, Any]) -> dict[str, Any]:
        fut = self._approval_future
        if fut is None or fut.done():
            return self._no_pending()
        text, tone = D.describe_decision(self._current_payload, decision)
        self._edited_args = None
        turn_chat = self._turn_chat_id
        if turn_chat:
            self._append_entry(turn_chat, {"role": "notice", "text": text, "tone": tone})
        fut.set_result(decision)
        return {"ok": True, "decision": decision, "notice": {"text": text, "tone": tone}}

    # -- decision methods called by the dialog --------------------------------
    def decide_email_send(self) -> dict[str, Any]:
        return self._resolve(D.email_send_decision())

    def decide_email_reject(self, feedback: str = "") -> dict[str, Any]:
        return self._resolve(D.email_reject_decision(str(feedback or "")))

    def decide_email_abort(self) -> dict[str, Any]:
        return self._resolve(D.email_abort_decision())

    def decide_fs(self, choice: str) -> dict[str, Any]:
        """Menu choice for a filesystem / guardrail / run_code approval.

        ``choice`` is one of ``y``, ``a``, ``n``, ``e`` (edit form) or ``esc``
        (menu cancelled). Edit returns ``{"ok": True, "edit": True, "payload": ...}``.
        """
        choice = str(choice or "").lower()
        if self._approval_future is None or self._approval_future.done():
            return self._no_pending()
        if choice == "e":
            if not self._current_payload.get("edit_fields"):
                return {"ok": False, "error": "This action has no editable fields."}
            return {"ok": True, "edit": True, "payload": self._current_payload}
        if choice == "esc":
            return self._resolve(D.fs_choice_decision(None, self._current_payload, self._edited_args))
        if choice not in ("y", "a", "n"):
            return {"ok": False, "error": f"Unknown choice: {choice!r}"}
        decision = D.fs_choice_decision(choice, self._current_payload, self._edited_args)
        if decision is None:
            return {"ok": True, "edit": True, "payload": self._current_payload}
        return self._resolve(decision)

    def apply_edit(self, values: dict[str, str]) -> dict[str, Any]:
        """Rebuild the permission payload from edited paths, or abort if a single field is empty."""
        if self._approval_future is None or self._approval_future.done():
            return self._no_pending()
        rebuilt, edited = D.apply_edit(self._current_payload, dict(values or {}), self._original_args)
        if rebuilt is None:
            return self._resolve(D.fs_aborted_decision())
        self._current_payload = rebuilt
        self._edited_args = edited
        return {"ok": True, "edit": False, "payload": rebuilt, "edited_args": edited}

    def decide_typed(self, entered: str) -> dict[str, Any]:
        word = str(self._current_payload.get("confirm_word") or "YES")
        return self._resolve(D.typed_yes_decision(str(entered or ""), word))

    def decide_typed_deny(self) -> dict[str, Any]:
        return self._resolve(D.blocked_or_denied_typed_decision())
