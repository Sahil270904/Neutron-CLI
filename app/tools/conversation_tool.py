"""Conversation recall tools — search and read saved desktop conversations.

The desktop app stores every chat transcript in ``.neutron/desktop_chats.json``.
These tools read that file directly (read-only), so from any conversation
(including a brand-new one started on the latest launch) Neutron can look up
and quote information from any earlier saved conversation.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from langchain_core.tools import tool

from app.config import get_settings
from app.tools.schemas import ReadConversationArgs, SearchConversationsArgs

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "so", "of", "to", "in",
    "on", "at", "by", "for", "with", "about", "from", "as", "is", "are", "was",
    "were", "be", "been", "being", "am", "do", "does", "did", "have", "has",
    "had", "i", "me", "my", "you", "your", "we", "our", "they", "their", "it",
    "its", "this", "that", "these", "those", "he", "him", "his", "she", "her",
    "what", "which", "who", "whom", "where", "when", "why", "how", "can",
    "could", "would", "should", "will", "shall", "may", "might", "please",
    "tell", "said", "say", "says", "asked", "ask", "anything", "something",
}
_SNIPPET_RADIUS = 180
_TOOL_CONTENT_MAX = 700
_PREVIEW_MAX = 200
_DEFAULT_TITLE = "New chat"


def _chats_path() -> Path:
    return get_settings().desktop_chats_path


def _load_chats() -> list[dict[str, Any]]:
    try:
        raw = json.loads(_chats_path().read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    chats: list[dict[str, Any]] = []
    for item in raw.get("chats") or []:
        if not isinstance(item, dict):
            continue
        chat_id = item.get("id")
        if not isinstance(chat_id, str) or not chat_id.startswith("desktop-"):
            continue
        transcript = item.get("transcript")
        if not isinstance(transcript, list):
            transcript = []
        entries = [entry for entry in transcript if isinstance(entry, dict)]
        chats.append(
            {
                "id": chat_id,
                "title": str(item.get("title") or _DEFAULT_TITLE),
                "created_at": str(item.get("created_at") or ""),
                "updated_at": str(item.get("updated_at") or item.get("created_at") or ""),
                "transcript": entries,
            }
        )
    return chats


def _entry_text(entry: dict[str, Any]) -> tuple[str, str]:
    role = str(entry.get("role") or "")
    if role == "tool":
        args = entry.get("args") or {}
        try:
            args_text = json.dumps(args, ensure_ascii=False, default=str)
        except Exception:
            args_text = str(args)
        parts = [str(entry.get("name") or "tool"), args_text, str(entry.get("content") or "")]
        return role, " ".join(part for part in parts if part.strip())
    if role == "error":
        lines = entry.get("lines") or []
        if isinstance(lines, list):
            return role, "\n".join(str(line) for line in lines)
        return role, str(lines)
    return role, str(entry.get("text") or "")


def _query_tokens(text: str) -> list[str]:
    raw = _WORD_RE.findall(str(text or "").lower())
    filtered = [tok for tok in raw if tok not in _STOPWORDS]
    return filtered or raw


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(str(text or "").lower())


def _match_count(tokens: list[str], words: list[str]) -> tuple[int, float]:
    matched = 0
    total = 0
    for tok in tokens:
        prefix = len(tok) >= 4
        count = sum(1 for w in words if w == tok or (prefix and w.startswith(tok)))
        if count:
            matched += 1
            total += count
    return matched, float(total)


def _score_text(text: str, tokens: list[str], phrase: str) -> float:
    words = _words(text)
    if not words:
        return 0.0
    matched, count = _match_count(tokens, words)
    if matched == 0:
        return 0.0
    score = count + matched * 1.5
    if phrase and phrase in " ".join(text.lower().split()):
        score += 5.0
    return score / max(len(tokens), 1)


def _snippet(text: str, tokens: list[str]) -> str:
    clean = " ".join(str(text or "").split())
    if not clean:
        return ""
    limit = _SNIPPET_RADIUS * 2
    if len(clean) <= limit:
        return clean
    lower = str(text).lower()
    positions = [pos for pos in (lower.find(tok) for tok in tokens) if pos >= 0]
    if not positions:
        return clean[:limit].rstrip() + "…"
    pos = min(positions)
    start = max(0, pos - _SNIPPET_RADIUS)
    end = min(len(text), pos + _SNIPPET_RADIUS)
    piece = " ".join(text[start:end].split())
    return ("…" if start > 0 else "") + piece + ("…" if end < len(text) else "")


def _preview(chat: dict[str, Any]) -> str:
    for entry in chat["transcript"]:
        if entry.get("role") == "user":
            text = " ".join(str(entry.get("text") or "").split())
            if text:
                if len(text) > _PREVIEW_MAX:
                    return text[: _PREVIEW_MAX - 1].rstrip() + "…"
                return text
    return ""


def _summary(chat: dict[str, Any]) -> dict[str, Any]:
    return {
        "chat_id": chat["id"],
        "title": chat["title"],
        "updated_at": chat["updated_at"],
        "entry_count": len(chat["transcript"]),
        "preview": _preview(chat),
    }


def _ordered(chats: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(chats, key=lambda c: c["updated_at"], reverse=True)


def _format_tool_content(content: str) -> str:
    clean = " ".join(str(content or "").split())
    if len(clean) > _TOOL_CONTENT_MAX:
        return clean[: _TOOL_CONTENT_MAX - 1].rstrip() + "…"
    return clean


def _format_entry(entry: dict[str, Any]) -> tuple[str, str]:
    role = str(entry.get("role") or "")
    if role == "user":
        return "User", str(entry.get("text") or "")
    if role == "assistant":
        return "Neutron", str(entry.get("text") or "")
    if role == "agent_note":
        return "Neutron (note)", str(entry.get("text") or "")
    if role == "tool":
        name = str(entry.get("name") or "tool")
        status = str(entry.get("status") or "")
        label = f"Tool {name}" + (f" [{status}]" if status else "")
        args = entry.get("args") or {}
        try:
            args_text = json.dumps(args, ensure_ascii=False, default=str)
        except Exception:
            args_text = str(args)
        content = _format_tool_content(str(entry.get("content") or ""))
        body = f"args={args_text}"
        if content:
            body += f" -> {content}"
        return label, body
    if role == "notice":
        return "Notice", str(entry.get("text") or "")
    if role == "error":
        lines = entry.get("lines") or []
        text = "\n".join(str(x) for x in lines) if isinstance(lines, list) else str(lines)
        return "Error", text
    return role or "Entry", str(entry.get("text") or "")


def _resolve_chat(
    chats: list[dict[str, Any]],
    chat_id: str | None,
    title: str | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if chat_id:
        for chat in chats:
            if chat["id"] == chat_id:
                return chat, None
        return None, {
            "ok": False,
            "error": f"No saved conversation with id '{chat_id}'.",
            "saved_conversations": [_summary(c) for c in _ordered(chats)[:10]],
        }
    if title:
        needle = title.strip().lower()
        exact = [c for c in chats if c["title"].strip().lower() == needle]
        matches = exact or [c for c in chats if needle in c["title"].lower()]
        if not matches:
            matches = [
                c
                for c in chats
                if any(needle in _entry_text(entry)[1].lower() for entry in c["transcript"])
            ]
        if len(matches) == 1:
            return matches[0], None
        if matches:
            return None, {
                "ok": False,
                "error": (
                    f"Multiple saved conversations match '{title}'. "
                    "Pass chat_id or a more specific title."
                ),
                "candidates": [_summary(c) for c in _ordered(matches)],
            }
        return None, {
            "ok": False,
            "error": f"No saved conversation matches '{title}'.",
            "saved_conversations": [_summary(c) for c in _ordered(chats)[:10]],
        }
    non_empty = [c for c in chats if c["transcript"]]
    pool = non_empty or chats
    if not pool:
        return None, {"ok": False, "error": "No saved conversations yet."}
    return max(pool, key=lambda c: c["updated_at"]), None


@tool(args_schema=SearchConversationsArgs)
def search_conversations(query: str = "", top_k: int = 5) -> str:
    """Search ALL saved conversations from earlier sessions (titles, messages and tool cards).

    Call this whenever the user refers to an earlier/past conversation, asks what was
    discussed before, or asks you to fetch/provide/recall information from any saved
    conversation. Pass specific keywords from the user's request as `query` (for
    example 'Orion launch date' or 'saved wifi password'). An empty query lists the
    most recent saved conversations, which is useful when the user asks what chats
    exist or the exact wording is unknown.

    Returns JSON with matching `results` (`chat_id`, `chat_title`, `role`,
    `snippet`, `score`) or, when nothing matches, the list of `saved_conversations`.
    After finding the right chat, call `read_conversation` with its `chat_id` (or
    title) to read the full transcript before answering. Never guess what an old
    conversation contained.
    """
    chats = _load_chats()
    clean_query = " ".join(str(query or "").split())
    ordered = _ordered(chats)
    if not clean_query:
        return json.dumps(
            {
                "ok": True,
                "query": "",
                "conversations": [_summary(c) for c in ordered[:top_k]],
                "message": (
                    "These are the most recently updated saved conversations. "
                    "Call read_conversation(chat_id=...) to read one in full."
                ),
            },
            ensure_ascii=False,
        )

    tokens = _query_tokens(clean_query)
    phrase = clean_query.lower()
    hits: list[dict[str, Any]] = []
    for chat in chats:
        title_score = _score_text(chat["title"], tokens, phrase)
        if title_score > 0:
            hits.append(
                {
                    "chat_id": chat["id"],
                    "chat_title": chat["title"],
                    "updated_at": chat["updated_at"],
                    "role": "title",
                    "entry_index": -1,
                    "snippet": chat["title"],
                    "score": round(title_score * 1.5, 2),
                }
            )
        for idx, entry in enumerate(chat["transcript"]):
            role, text = _entry_text(entry)
            if role not in ("user", "assistant", "agent_note", "tool", "notice", "error"):
                continue
            score = _score_text(text, tokens, phrase)
            if score <= 0:
                continue
            hits.append(
                {
                    "chat_id": chat["id"],
                    "chat_title": chat["title"],
                    "updated_at": chat["updated_at"],
                    "role": role,
                    "entry_index": idx,
                    "snippet": _snippet(text, tokens),
                    "score": round(score, 2),
                }
            )

    hits.sort(key=lambda h: (h["score"], h["updated_at"]), reverse=True)
    if not hits:
        return json.dumps(
            {
                "ok": True,
                "query": clean_query,
                "results": [],
                "saved_conversations": [_summary(c) for c in ordered[:10]],
                "message": (
                    "No saved conversation matched those keywords. Try different "
                    "keywords, or read one of the saved_conversations below."
                ),
            },
            ensure_ascii=False,
        )
    return json.dumps(
        {
            "ok": True,
            "query": clean_query,
            "results": hits[:top_k],
            "message": "Call read_conversation with a chat_id or title to read the full transcript.",
        },
        ensure_ascii=False,
    )


@tool(args_schema=ReadConversationArgs)
def read_conversation(
    chat_id: str | None = None,
    title: str | None = None,
    max_chars: int = 12000,
) -> str:
    """Read the full transcript of a saved conversation (read-only).

    Use after `search_conversations`, or directly when the user names a chat or asks
    about the last/most recent conversation. Identify the chat by `chat_id` (from
    search results), or by `title` (exact or partial, case-insensitive; falls back to
    a phrase search inside transcripts). Omit both to read the most recently updated
    non-empty conversation.

    Returns JSON with `chat` metadata (`id`, `title`, `created_at`, `updated_at`) and
    the formatted `transcript` (User / Neutron / tool lines). `truncated` is true when
    the transcript exceeded `max_chars`. Base your answer only on this transcript;
    never invent past-chat content.
    """
    chats = _load_chats()
    chat, error = _resolve_chat(chats, chat_id, title)
    if error is not None:
        return json.dumps(error, ensure_ascii=False)
    assert chat is not None

    lines: list[str] = []
    for entry in chat["transcript"]:
        label, text = _format_entry(entry)
        body = str(text or "").strip()
        if not body:
            continue
        lines.append(f"[{label}] {body}")
    full = "\n\n".join(lines)
    truncated = len(full) > max_chars
    shown = full[:max_chars].rstrip() + "\n… (truncated)" if truncated else full
    return json.dumps(
        {
            "ok": True,
            "chat": {
                "id": chat["id"],
                "title": chat["title"],
                "created_at": chat["created_at"],
                "updated_at": chat["updated_at"],
                "entry_count": len(chat["transcript"]),
            },
            "transcript": shown,
            "transcript_note": "" if lines else "This saved conversation has no messages yet.",
            "truncated": truncated,
            "total_chars": len(full),
        },
        ensure_ascii=False,
    )
