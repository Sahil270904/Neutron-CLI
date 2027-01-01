"""Smoke test for saved-conversation recall tools + fresh-chat-on-boot bridge.

Run:  .\\.venv\\Scripts\\python.exe scripts\\smoke_test_conversations.py

Uses a temporary chats file and temporary desktop history file so the user's
real .neutron state is never touched.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="neutron_convo_smoke_"))
_CHATS = _TMP / "desktop_chats.json"
os.environ["NEUTRON_DESKTOP_CHATS_FILE"] = str(_CHATS)

from langchain_core.messages import AIMessage, AIMessageChunk  # noqa: E402

from app.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.tools.conversation_tool import read_conversation, search_conversations  # noqa: E402
from app.tools.guardrails import is_guarded_tool  # noqa: E402
from app.tools.registry import ALL_TOOLS, TOOLS_BY_NAME  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASS if condition else FAIL).append(name)
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail else ""))


def call(tool, args: dict) -> dict:
    return json.loads(tool.invoke(args))


FIXTURE = {
    "version": 1,
    "active_id": "desktop-333333333333",
    "chats": [
        {
            "id": "desktop-111111111111",
            "title": "Orion launch plan",
            "created_at": "2026-12-20T10:00:00.000000+00:00",
            "updated_at": "2026-12-20T10:05:00.000000+00:00",
            "transcript": [
                {"role": "user", "text": "When is the Orion launch date?"},
                {
                    "role": "tool",
                    "id": "t1",
                    "name": "rag_search",
                    "args": {"query": "Orion launch"},
                    "status": "ok",
                    "content": '{"results": []}',
                },
                {"role": "assistant", "text": "The Orion launch is scheduled for March 14, 2027."},
            ],
        },
        {
            "id": "desktop-222222222222",
            "title": "WiFi and router",
            "created_at": "2026-12-29T09:00:00.000000+00:00",
            "updated_at": "2026-12-29T09:10:00.000000+00:00",
            "transcript": [
                {"role": "user", "text": "Please remember my guest wifi password"},
                {"role": "assistant", "text": "Your guest WiFi password is bluefalcon42."},
            ],
        },
        {
            "id": "desktop-333333333333",
            "title": "New chat",
            "created_at": "2026-12-30T08:00:00.000000+00:00",
            "updated_at": "2026-12-30T08:00:00.000000+00:00",
            "transcript": [],
        },
        {
            "id": "desktop-444444444444",
            "title": "Orion follow-up",
            "created_at": "2026-12-15T08:00:00.000000+00:00",
            "updated_at": "2026-12-15T08:30:00.000000+00:00",
            "transcript": [
                {"role": "user", "text": "What did we decide about the payload?"},
                {"role": "assistant", "text": "The payload review moves to February."},
            ],
        },
        {
            "id": "cli-999999999999",
            "title": "CLI chat should be ignored",
            "updated_at": "2026-12-30T09:00:00.000000+00:00",
            "transcript": [{"role": "user", "text": "Orion secret from CLI"}],
        },
    ],
}
_CHATS.write_text(json.dumps(FIXTURE), encoding="utf-8")


print("=== registration ===")
check("search_conversations registered", "search_conversations" in TOOLS_BY_NAME)
check("read_conversation registered", "read_conversation" in TOOLS_BY_NAME)
check("both tools are in ALL_TOOLS", all(t in ALL_TOOLS for t in (search_conversations, read_conversation)))
check("conversation tools need no approval", not is_guarded_tool("search_conversations") and not is_guarded_tool("read_conversation"))
check("settings path honors env override", get_settings().desktop_chats_path == _CHATS)

print("=== search_conversations ===")
listed = call(search_conversations, {"query": "", "top_k": 10})
ids = [c["chat_id"] for c in listed.get("conversations", [])]
check("empty query lists recent chats newest first", ids == ["desktop-333333333333", "desktop-222222222222", "desktop-111111111111", "desktop-444444444444"], str(ids))
check("CLI/non-desktop chats are ignored", "cli-999999999999" not in ids)
check("listing includes preview + entry count", listed["conversations"][1]["preview"].startswith("Please remember") and listed["conversations"][1]["entry_count"] == 2)
limited = call(search_conversations, {"query": "", "top_k": 2})
check("top_k limits listed chats", len(limited["conversations"]) == 2)

res = call(search_conversations, {"query": "Orion launch date"})
hits = res.get("results", [])
check("keyword search finds the Orion chat", any(h["chat_id"] == "desktop-111111111111" for h in hits), str([h["chat_id"] for h in hits]))
check("search snippet contains the answer", any("March 14, 2027" in h["snippet"] for h in hits))
check("search hits carry title/role/updated_at", all({"chat_title", "role", "updated_at", "score"} <= set(h) for h in hits))

res = call(search_conversations, {"query": "bluefalcon42"})
check("search finds exact token in a different saved chat", res["results"] and res["results"][0]["chat_id"] == "desktop-222222222222")
res = call(search_conversations, {"query": "wifi password"})
check("search matches multiple keywords", res["results"] and res["results"][0]["chat_id"] == "desktop-222222222222")
res = call(search_conversations, {"query": "Orion"})
check("search matches by chat title too", any(h["role"] == "title" and h["chat_id"] == "desktop-111111111111" for h in res["results"]))
res = call(search_conversations, {"query": "zzzznotfound"})
check("no match returns empty results + saved list + guidance", res.get("results") == [] and len(res.get("saved_conversations", [])) >= 1 and "No saved conversation" in res.get("message", ""))

print("=== read_conversation ===")
res = call(read_conversation, {"chat_id": "desktop-111111111111"})
check("read by chat_id returns metadata", res.get("ok") and res["chat"]["id"] == "desktop-111111111111" and res["chat"]["title"] == "Orion launch plan")
text = res.get("transcript", "")
check("transcript has user, tool and assistant lines", "[User] When is the Orion launch date?" in text and "[Tool rag_search [ok]]" in text and "[Neutron] The Orion launch is scheduled for March 14, 2027." in text)
check("not truncated for a short chat", res.get("truncated") is False and res.get("total_chars") == len(text))

res = call(read_conversation, {"title": "launch plan"})
check("read by partial title (case-insensitive)", res.get("ok") and res["chat"]["id"] == "desktop-111111111111")
res = call(read_conversation, {"title": "orion"})
check("ambiguous title returns candidates instead of guessing", res.get("ok") is False and {c["chat_id"] for c in res.get("candidates", [])} == {"desktop-111111111111", "desktop-444444444444"})
res = call(read_conversation, {"title": "bluefalcon42"})
check("title fallback searches transcript text", res.get("ok") and res["chat"]["id"] == "desktop-222222222222")
res = call(read_conversation, {})
check("no args reads most recent non-empty chat", res.get("ok") and res["chat"]["id"] == "desktop-222222222222")
res = call(read_conversation, {"chat_id": "desktop-111111111111", "max_chars": 100})
check("max_chars truncates with flag", res.get("ok") and res["truncated"] is True and res["total_chars"] > 100 and res["transcript"].endswith("… (truncated)"))
res = call(read_conversation, {"chat_id": "desktop-missing"})
check("missing chat_id returns error + saved list", res.get("ok") is False and "saved_conversations" in res)


print("=== bridge integration: fresh chat on boot + recall ===")
from desktop import bridge as bridge_mod  # noqa: E402
from desktop.bridge import DesktopBridge  # noqa: E402

bridge_mod._HISTORY_FILE = _TMP / "desktop_history.json"


class StubGraph:
    def __init__(self, reply: str) -> None:
        self.reply = reply

    def stream(self, graph_input, config=None, stream_mode=None):
        yield ("messages", (AIMessageChunk(content=self.reply), {"langgraph_node": "agent"}))

    def get_state(self, config):
        return SimpleNamespace(values={"messages": [AIMessage(content=self.reply)]}, tasks=[])


def wait_idle(bridge: DesktopBridge, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        bridge.poll()
        if not bridge._busy:
            return
        time.sleep(0.02)
    raise TimeoutError("bridge stayed busy")


b1 = DesktopBridge(graph=StubGraph("Noted, quokka."), state_file=None)
active = b1.list_chats()["active_id"]
check("bridge uses the configured chats file", _CHATS.exists() and active == "desktop-333333333333", active)
reply = "Noted, quokka. The vault code quokka-4411 is saved there."
b1._graph = StubGraph(reply)
out = b1.send("Integration quokka fact: the vault code is quokka-4411.")
check("bridge send accepted", out.get("ok") is True)
wait_idle(b1)

res = call(search_conversations, {"query": "quokka vault code"})
check("chat saved by the bridge is recallable", bool(res.get("results")) and res["results"][0]["chat_id"] == out["chat_id"], str(res.get("results", [])[:1]))
res = call(read_conversation, {"chat_id": out["chat_id"]})
check("bridge transcript readable end to end", "quokka-4411" in res.get("transcript", "") and "[Neutron]" in res.get("transcript", ""))

b2 = DesktopBridge(graph=StubGraph("hi"), state_file=None)
listed2 = b2.list_chats()
check("relaunch opens a new empty chat", listed2["active_id"] != out["chat_id"] and b2._active_chat()["title"] == "New chat" and b2._active_chat()["transcript"] == [])
check("previous bridge chat stays in the chat list", any(c["id"] == out["chat_id"] for c in listed2["chats"]))
opened = b2.open_chat(out["chat_id"])
check("previous bridge chat opens with its transcript", any("quokka-4411" in str(e.get("text") or "") for e in opened["chat"]["transcript"]))
b1.shutdown()
b2.shutdown()

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
shutil.rmtree(_TMP, ignore_errors=True)
raise SystemExit(1 if FAIL else 0)
