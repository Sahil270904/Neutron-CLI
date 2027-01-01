"""Headless smoke test for the Neutron desktop bridge (no pywebview, no LLM, no DB).

Run:  .venv\\Scripts\\python.exe desktop\\smoke_test.py
Drives DesktopBridge with a fake graph and checks events, chat persistence,
streaming and every approval path. Uses temp files only, so the real
.neutron/ desktop state is never touched.
"""

from __future__ import annotations

import itertools
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage  # noqa: E402
from langgraph.types import Command  # noqa: E402

from app.tools.fs_permissions import SESSION_ALLOWLIST  # noqa: E402
from desktop import bridge as bridge_mod  # noqa: E402
from desktop.bridge import DesktopBridge  # noqa: E402

_TMP_ROOT = Path(tempfile.mkdtemp(prefix="neutron-smoke-"))
_TMP_SEQ = itertools.count(1)
# Keep the real input-history file untouched during tests.
bridge_mod._HISTORY_FILE = _TMP_ROOT / "desktop_history.json"


def _fresh_state() -> Path:
    return _TMP_ROOT / f"chats-{next(_TMP_SEQ)}.json"


class FakeGraph:
    """Mimics the slice of the LangGraph API that iter_turn uses."""

    def __init__(self, scripts: dict[str, list[tuple]] | None = None, replies: dict[str, str] | None = None) -> None:
        self.scripts = scripts or {}
        self.replies = replies or {}
        self.resumes: list[object] = []
        self.threads: list[object] = []
        self._steps: list[tuple] = []
        self._reply = ""

    def stream(self, graph_input, config=None, stream_mode=None):
        self.threads.append(((config or {}).get("configurable") or {}).get("thread_id"))
        if isinstance(graph_input, Command):
            self.resumes.append(graph_input.resume)
        else:
            text = graph_input["messages"][0].content
            self._steps = list(self.scripts.get(text, []))
            self._reply = self.replies.get(text, "done")
        while self._steps:
            step = self._steps.pop(0)
            kind = step[0]
            if kind == "wait":
                step[1].wait(5)
                continue
            if kind == "interrupt":
                yield {"__interrupt__": [SimpleNamespace(value=step[1])]}
                return
            if kind == "token":
                yield ("messages", (AIMessageChunk(content=step[1]), {"langgraph_node": "agent"}))
                continue
            if kind == "token_other":
                yield ("messages", (AIMessageChunk(content=step[1]), {"langgraph_node": "tools"}))
                continue
            yield {kind: step[1]}

    def get_state(self, config):
        self.threads.append(((config or {}).get("configurable") or {}).get("thread_id"))
        return SimpleNamespace(values={"messages": [AIMessage(content=self._reply)]}, tasks=[])


def wait_for(bridge: DesktopBridge, event_type: str, timeout: float = 5.0) -> tuple[list[dict], dict]:
    """Collect events until one of ``event_type`` arrives."""
    seen: list[dict] = []
    deadline = time.time() + timeout
    while time.time() < deadline:
        for ev in bridge.poll():
            seen.append(ev)
            if ev.get("type") == event_type:
                return seen, ev
        time.sleep(0.02)
    raise TimeoutError(f"timed out waiting for {event_type!r}; saw {[e.get('type') for e in seen]}")


def make_bridge(
    scripts: dict[str, list[tuple]] | None = None,
    replies: dict[str, str] | None = None,
    *,
    state_file: Path | None = None,
    username: str = "tester",
) -> DesktopBridge:
    graph = FakeGraph(scripts, replies)
    bridge = DesktopBridge(graph=graph, state_file=state_file or _fresh_state())
    bridge._username = username
    bridge._graph = graph
    bridge._logged_in = True
    return bridge


def check(condition: bool, label: str) -> None:
    print(f"  {'ok  ' if condition else 'FAIL'}  {label}")
    if not condition:
        raise AssertionError(label)


def scenario_plain_chat() -> None:
    print("plain chat + tool card + auto title")
    gate = threading.Event()
    b = make_bridge({
        "hello": [
            ("wait", gate),
            ("agent", {"messages": [AIMessage(content="", tool_calls=[{"name": "lookup_contact", "args": {"name": "Rahul"}, "id": "c1"}])]}),
            ("tools", {"messages": [ToolMessage(content='{"ok": true}', tool_call_id="c1", name="lookup_contact")]}),
            ("agent", {"messages": [AIMessage(content="Found Rahul.")]}),
        ],
    }, replies={"hello": "Found Rahul."})
    first_id = b.list_chats()["active_id"]
    second = b.new_chat("Second")
    check(second["ok"] and second["active_id"] != first_id, "new_chat creates a second chat")
    check(b.open_chat(first_id)["ok"] is True, "open_chat switches back to the first chat")
    out = b.send("hello")
    check(out.get("ok") is True and out.get("chat_id") == first_id, "send accepted on the active desktop chat")
    check(str(out.get("chat_id", "")).startswith("desktop-"), "chat id uses the desktop-* namespace")
    check(out.get("title") == "hello", "first message auto-titles the chat")
    check(b.send("again")["ok"] is False, "second send rejected while busy")
    check(b.new_chat()["ok"] is False, "new_chat rejected while busy")
    check(b.open_chat(second["active_id"])["ok"] is False, "switching chats rejected while busy")
    check(b.delete_chat(first_id)["ok"] is False, "delete rejected while busy")
    check(b.clear_transcript()["ok"] is False, "clear rejected while busy")
    gate.set()
    evs, _ = wait_for(b, "turn_done")
    final = next((e for e in evs if e["type"] == "final"), {"reply": None})
    types = [e["type"] for e in evs]
    check(final["reply"] == "Found Rahul.", "final reply received")
    check("tool_start" in types and "tool_result" in types, "tool start/result events emitted")
    check(any(e["type"] == "chats" and any(c["title"] == "hello" for c in e.get("chats", [])) for e in evs), "chats event carries the auto title")
    check(all(e["type"] != "error" for e in evs), "no error events")
    check(b._busy is False, "busy cleared after turn_done")

    transcript = b.open_chat(first_id)["chat"]["transcript"]
    check([e["role"] for e in transcript] == ["user", "tool", "assistant"], "transcript stores user, tool card and answer")
    tool = transcript[1]
    check(tool["name"] == "lookup_contact" and tool["status"] == "ok" and tool["content"] == '{"ok": true}', "tool card completed and persisted")
    check(transcript[2]["text"] == "Found Rahul.", "assistant answer persisted")


def scenario_chat_management() -> None:
    print("chat list: new / open / rename / delete / clear / persistence")
    state = _fresh_state()
    b = make_bridge(state_file=state)
    bo = b._bootstrap()
    required = {"version", "username", "active_id", "active_chat", "chats", "model", "provider",
                "approvals_on", "email_mode", "tools_total", "commands", "help", "history"}
    check(required.issubset(bo), "bootstrap has the compact fields")
    check(not ({"suggestions", "tool_groups", "thread_id"} & set(bo)), "bootstrap drops the old preloaded fields")
    check(any(c["cmd"] == "/new" for c in bo["commands"]), "commands include /new")
    check(isinstance(bo["tools_total"], int) and bo["tools_total"] >= 0, "tools_total is a count only")
    first_id = bo["active_id"]
    check(first_id.startswith("desktop-") and len(bo["chats"]) == 1, "starts with one desktop-* chat")
    raw = json.loads(state.read_text(encoding="utf-8"))
    check(raw["active_id"] == first_id and [c["id"] for c in raw["chats"]] == [first_id], "chats persisted to the state file")
    check(all(c["id"].startswith("desktop-") for c in raw["chats"]), "state file holds only desktop-* ids")

    SESSION_ALLOWLIST.allow("write", Path("D:\\tmp"))
    res = b.new_chat()
    second_id = res["active_id"]
    check(res["ok"] and second_id != first_id and res["chat"]["title"] == "New chat", "new_chat creates and activates a chat")
    check(len(res["chats"]) == 2 and res["chats"][0]["id"] == second_id, "new chat is listed first")
    check(not SESSION_ALLOWLIST.snapshot(), "new chat clears the session allowlist")
    check(any(e.get("type") == "chats" for e in b.poll()), "chats event emitted")

    res = b.rename_chat(first_id, "  My   Chat  ")
    check(res["ok"] and res["title"] == "My Chat" and any(c["id"] == first_id and c["title"] == "My Chat" for c in res["chats"]), "rename normalises whitespace")
    res = b.rename_chat(first_id, "")
    check(res["ok"] and res["title"] == "New chat", "empty rename falls back to the default title")
    check(b.rename_chat("desktop-missing", "x")["ok"] is False, "rename of a missing chat fails")

    res = b.open_chat(first_id)
    check(res["ok"] and res["active_id"] == first_id and res["chat"]["id"] == first_id, "open_chat switches the active chat")
    b._graph.replies["temp"] = "Temp reply."
    b.send("temp")
    wait_for(b, "turn_done")
    check(len(b.open_chat(first_id)["chat"]["transcript"]) == 2, "message stored in the opened chat")
    res = b.clear_transcript(first_id)
    check(res["ok"] and res["chat"]["transcript"] == [] and res["active_id"] == first_id, "clear_transcript empties this chat")

    res = b.delete_chat(second_id)
    check(res["ok"] and res["deleted"] == second_id and res["active_id"] == first_id and len(res["chats"]) == 1, "deleting an inactive chat keeps the active one")
    res = b.delete_chat(first_id)
    check(res["ok"] and res["active_id"] != first_id and res["active_id"] == res["chat"]["id"] and len(res["chats"]) == 1, "deleting the last chat creates a fresh one")
    check(b.delete_chat("desktop-nope")["ok"] is False, "delete of a missing chat fails")
    check(b.open_chat("desktop-nope")["ok"] is False, "open of a missing chat fails")

    b._graph.replies["remember me"] = "Got it."
    out = b.send("remember me")
    wait_for(b, "turn_done")
    fresh_id = out["chat_id"]
    check(out.get("title") == "remember me", "auto-title on the fresh chat's first message")

    b2 = make_bridge(state_file=state)
    listed = b2.list_chats()
    boot_id = listed["active_id"]
    check(listed["ok"] and boot_id != fresh_id, "restart starts a fresh chat instead of resuming the old one")
    check(any(c["id"] == fresh_id and c["title"] == "remember me" for c in listed["chats"]), "saved conversations stay in the chat list")
    boot_chat = b2._bootstrap()["active_chat"]
    check(boot_chat["id"] == boot_id and boot_chat["title"] == "New chat" and boot_chat["transcript"] == [], "fresh chat is empty and active on boot")
    opened = b2.open_chat(fresh_id)
    transcript = opened["chat"]["transcript"]
    check([e["role"] for e in transcript] == ["user", "assistant"] and transcript[1]["text"] == "Got it.", "old conversation can be opened with its transcript intact")
    check("remember me" in b2._bootstrap()["history"], "input history survives a restart")

    b3 = make_bridge(state_file=state)
    listed3 = b3.list_chats()
    empty_defaults = [c for c in listed3["chats"] if c["title"] == "New chat"]
    check(
        listed3["active_id"] == boot_id
        and len(empty_defaults) == 1
        and len(listed3["chats"]) == len(listed["chats"]),
        "relaunch reuses the saved empty chat instead of piling up blank chats",
    )

    bad_state = _fresh_state()
    bad_state.write_text(json.dumps({
        "active_id": "main",
        "chats": [
            {"id": "main", "title": "CLI", "transcript": []},
            {"id": "cli-12345678", "title": "CLI 2", "transcript": []},
            {"id": "desktop-aaaaaaaaaaaa", "title": "Mine", "transcript": [
                {"role": "tool", "id": "t1", "name": "x", "status": "running", "content": ""},
            ]},
        ],
    }), encoding="utf-8")
    b3 = make_bridge(state_file=bad_state)
    res = b3.list_chats()
    ids = [c["id"] for c in res["chats"]]
    check("desktop-aaaaaaaaaaaa" in ids and all(i.startswith("desktop-") for i in ids), "CLI/main checkpoints are rejected from desktop state")
    check(len(ids) == 2 and res["active_id"] in ids and res["active_id"] != "desktop-aaaaaaaaaaaa", "boot adds and activates a fresh chat while keeping old desktop chats")
    active = b3._bootstrap()["active_chat"]
    check(active["id"] == res["active_id"] and active["title"] == "New chat" and active["transcript"] == [], "fresh boot chat is empty")
    stale = b3.open_chat("desktop-aaaaaaaaaaaa")["chat"]["transcript"][0]
    check(stale["status"] == "error" and "Interrupted" in stale["content"], "stale running tool is repaired on load")


def scenario_streaming() -> None:
    print("token streaming: answer, note before tools, streamed-only fallback")
    b = make_bridge({
        "stream": [
            ("token", "Hello"),
            ("token_other", "[noise]"),
            ("token", " there"),
            ("token", "!"),
            ("agent", {"messages": [AIMessage(content="Hello there!")]}),
        ],
    }, replies={"stream": "Hello there!"})
    out = b.send("stream")
    check(out["ok"] is True, "stream send accepted")
    evs, _ = wait_for(b, "turn_done")
    tokens = [e["text"] for e in evs if e["type"] == "token"]
    check("".join(tokens) == "Hello there!", "tokens preserve whitespace and skip non-agent nodes")
    final = next((e for e in evs if e["type"] == "final"), {})
    check(final.get("reply") == "Hello there!" and final.get("streamed") is True, "final reply flagged as streamed")
    transcript = b._active_chat()["transcript"]
    check([e["role"] for e in transcript] == ["user", "assistant"], "single assistant entry stored")
    check(transcript[-1]["text"] == "Hello there!", "assistant entry matches the reply")

    b = make_bridge({
        "check": [
            ("token", "Let me check."),
            ("agent", {"messages": [AIMessage(content="Let me check.", tool_calls=[{"name": "lookup_contact", "args": {"name": "Rahul"}, "id": "c1"}])]}),
            ("tools", {"messages": [ToolMessage(content='{"ok": true}', tool_call_id="c1", name="lookup_contact")]}),
            ("token", " Done."),
            ("agent", {"messages": [AIMessage(content="Done.")]}),
        ],
    }, replies={"check": "Done."})
    b.send("check")
    evs, _ = wait_for(b, "turn_done")
    commits = [e for e in evs if e["type"] == "stream_commit"]
    check(len(commits) == 1 and commits[0]["role"] == "agent_note" and commits[0]["text"] == "Let me check.", "streamed note before a tool commits once as agent_note")
    transcript = b._active_chat()["transcript"]
    check([e["role"] for e in transcript] == ["user", "agent_note", "tool", "assistant"], "transcript keeps note, tool card and answer")
    check(transcript[-1]["text"] == "Done.", "answer stored after the tool")
    final = next((e for e in evs if e["type"] == "final"), {})
    check(final.get("reply") == "Done." and final.get("streamed") is True, "final reply after tool is flagged streamed")

    b = make_bridge({"only": [("token", "Just "), ("token", "streamed.")]}, replies={"only": ""})
    b.send("only")
    evs, _ = wait_for(b, "turn_done")
    final = next((e for e in evs if e["type"] == "final"), {})
    check(final.get("reply") == "Just streamed." and final.get("streamed") is True, "streamed text becomes the final reply when the snapshot is empty")
    check(b._active_chat()["transcript"][-1]["text"] == "Just streamed.", "fallback reply persisted")


def scenario_thread_isolation() -> None:
    print("desktop and CLI thread ids never collide")
    b = make_bridge({"hi": []}, replies={"hi": "Hello."})
    out = b.send("hi")
    wait_for(b, "turn_done")
    chat_id = out["chat_id"]
    check(bool(b._graph.threads) and all(t == chat_id for t in b._graph.threads), "graph only ever sees the desktop chat id")
    check(all(str(t).startswith("desktop-") for t in b._graph.threads), "thread id is desktop-*")
    check(not any(t == "main" or str(t).startswith("cli-") for t in b._graph.threads), "thread id is never the CLI's")
    second = b.new_chat()
    b.send("hi")
    wait_for(b, "turn_done")
    ids = set(b._graph.threads)
    check(second["active_id"] in ids and chat_id in ids, "each chat uses its own thread id")


def scenario_email_approve() -> None:
    print("email approval — approve")
    payload = {"type": "email_approval", "tool_call_id": "c1", "action": "send_email", "to": "a@b.c", "subject": "Hi", "body": "Hello"}
    b = make_bridge({"mail": [("interrupt", payload)]}, replies={"mail": "Sent."})
    b.send("mail")
    _, appr = wait_for(b, "approval")
    check(appr["kind"] == "email" and appr["payload"]["to"] == "a@b.c", "email approval event surfaced")
    check(b._phase == "approval", "phase is approval")
    res = b.decide_email_send()
    check(res["ok"] and res["decision"] == {"approved": True}, "send decision dict matches CLI")
    check(res["notice"] == {"text": "Email approved — sending", "tone": "ok"}, "send notice")
    wait_for(b, "turn_done")
    check(b._graph.resumes == [{"approved": True}], "resume payload delivered to graph")
    notices = [e for e in b._active_chat()["transcript"] if e["role"] == "notice"]
    check(len(notices) == 1 and notices[0]["text"] == "Email approved — sending" and notices[0]["tone"] == "ok", "approval notice persisted in transcript")


def scenario_email_reject_abort() -> None:
    print("email approval — reject with feedback, abort")
    payload = {"type": "email_approval", "tool_call_id": "c1", "action": "send_email", "to": "a@b.c", "subject": "Hi", "body": ""}
    b = make_bridge({"mail": [("interrupt", payload)]})
    b.send("mail")
    wait_for(b, "approval")
    res = b.decide_email_reject("make it shorter")
    check(res["decision"] == {"approved": False, "feedback": "make it shorter"}, "reject+feedback decision")
    check(res["notice"]["text"] == "Email rejected · feedback: make it shorter", "reject notice")
    wait_for(b, "turn_done")

    b = make_bridge({"mail": [("interrupt", payload)]})
    b.send("mail")
    wait_for(b, "approval")
    res = b.decide_email_abort()
    check(res["decision"] == {"approved": False, "feedback": "User aborted the approval prompt."}, "abort decision")
    check(res["notice"] == {"text": "Email cancelled", "tone": "muted"}, "abort notice")
    wait_for(b, "turn_done")


def scenario_fs_menu_allow_session() -> None:
    print("fs approval — allow session")
    payload = {
        "type": "fs_permission", "tool_call_id": "c1", "tool": "write_text_file", "action": "WRITE_FILE",
        "paths": ["D:\\tmp\\a.txt"], "path_labels": ["File"], "preview": "hi", "warnings": [],
        "scope_folder": "D:\\tmp", "can_allow_session": True, "edit_fields": ["file_path"],
        "tool_args": {"file_path": "D:\\tmp\\a.txt", "content": "hi"},
    }
    b = make_bridge({"write": [("interrupt", payload)]})
    b.send("write")
    wait_for(b, "approval")
    res = b.decide_fs("a")
    check(res["decision"] == {"approved": True, "allow_session": True, "scope_folder": "D:\\tmp"}, "allow-session decision")
    check(res["notice"]["text"].startswith("Allowed for this session inside D:\\tmp"), "allow-session notice")
    wait_for(b, "turn_done")


def scenario_fs_edit_and_abort() -> None:
    print("fs approval — edit path (two fields) + single-field empty abort")
    payload = {
        "type": "fs_permission", "tool_call_id": "c1", "tool": "move_or_rename", "action": "MOVE",
        "paths": ["D:\\tmp\\a.txt", "D:\\tmp\\b.txt"], "path_labels": ["From", "To"], "preview": "move",
        "warnings": [], "scope_folder": "D:\\tmp", "can_allow_session": True,
        "edit_fields": ["src_path", "dst_path"],
        "tool_args": {"src_path": "D:\\tmp\\a.txt", "dst_path": "D:\\tmp\\b.txt"},
    }
    b = make_bridge({"move": [("interrupt", payload)]})
    b.send("move")
    wait_for(b, "approval")
    check(b.decide_fs("e")["edit"] is True, "edit request returns edit form flag")
    res = b.apply_edit({"src_path": "D:\\tmp\\a.txt", "dst_path": "D:\\tmp\\c.txt"})
    check(res["ok"] and res["edit"] is False, "apply_edit rebuilds payload")
    check(res["payload"]["paths"] == ["D:\\tmp\\a.txt", "D:\\tmp\\c.txt"], "rebuilt payload shows new path")
    check(res["edited_args"] == {"dst_path": "D:\\tmp\\c.txt"}, "edited_args diff computed")
    res = b.decide_fs("y")
    check(res["decision"] == {"approved": True, "edited_args": {"dst_path": "D:\\tmp\\c.txt"}}, "allow with edited_args")
    check(res["notice"]["text"].startswith("Edited target & allowed"), "edited notice")
    wait_for(b, "turn_done")

    single = {
        "type": "fs_permission", "tool_call_id": "c1", "tool": "read_text_file", "action": "READ_FILE",
        "paths": ["D:\\tmp\\a.txt"], "path_labels": ["File"], "preview": "x", "warnings": [],
        "scope_folder": "D:\\tmp", "can_allow_session": True, "edit_fields": ["path"],
        "tool_args": {"path": "D:\\tmp\\a.txt"},
    }
    b = make_bridge({"read": [("interrupt", single)]})
    b.send("read")
    wait_for(b, "approval")
    check(b.decide_fs("e")["edit"] is True, "single edit form requested")
    res = b.apply_edit({"path": ""})
    check(res["decision"] == {"approved": False, "aborted": True}, "empty single field aborts with CLI dict")
    check(res["notice"]["text"].startswith("Cancelled — read_text_file"), "abort notice")
    wait_for(b, "turn_done")


def scenario_fs_deny_and_escape() -> None:
    print("fs approval — deny / Esc")
    payload = {
        "type": "tool_approval", "tool": "web_fetch", "tool_call_id": "c1", "action": "GUARDRAIL_READ",
        "risk_tier": "READ", "summary": ["Tool:     web_fetch", "URL:      https://example.com"],
        "preview": "", "warnings": [], "blocked": None, "requires_typed_yes": False,
        "confirm_word": None, "can_allow_session": False, "scope_folder": None,
        "tool_args": {"url": "https://example.com"},
    }
    b = make_bridge({"fetch": [("interrupt", payload)]})
    b.send("fetch")
    wait_for(b, "approval")
    res = b.decide_fs("n")
    check(res["decision"] == {"approved": False, "aborted": False}, "deny decision")
    check(res["notice"]["text"].startswith("Denied — web_fetch"), "deny notice")
    wait_for(b, "turn_done")

    b = make_bridge({"fetch": [("interrupt", payload)]})
    b.send("fetch")
    wait_for(b, "approval")
    res = b.decide_fs("esc")
    check(res["decision"] == {"approved": False, "aborted": True}, "Esc gives aborted decision")
    wait_for(b, "turn_done")


def scenario_typed_and_blocked() -> None:
    print("typed-YES + blocked approvals")
    payload = {
        "type": "tool_approval", "tool": "run_command", "tool_call_id": "c1", "action": "GUARDRAIL_DESTRUCTIVE",
        "risk_tier": "DESTRUCTIVE", "summary": ["Command:  Remove-Item -Recurse x"], "preview": "",
        "warnings": ["DESTRUCTIVE action: type YES (not just y) to confirm."], "blocked": None,
        "requires_typed_yes": True, "confirm_word": "YES", "can_allow_session": False,
        "scope_folder": None, "tool_args": {"command": "Remove-Item -Recurse x"},
    }
    b = make_bridge({"del": [("interrupt", payload)]})
    b.send("del")
    _, appr = wait_for(b, "approval")
    check(appr["kind"] == "typed", "typed-YES kind classified")
    res = b.decide_typed("yes")
    check(res["decision"] == {"approved": False, "aborted": False, "typed_yes": False}, "wrong word denies")
    wait_for(b, "turn_done")

    b = make_bridge({"del": [("interrupt", payload)]})
    b.send("del")
    wait_for(b, "approval")
    res = b.decide_typed("  YES ")
    check(res["decision"] == {"approved": True, "typed_yes": True}, "exact word approves")
    check(res["notice"]["text"].startswith("Approved with typed YES"), "typed notice")
    wait_for(b, "turn_done")

    blocked = dict(payload, blocked="hard-blocked by NEUTRON_ALLOW_HARD_BLOCKED_COMMANDS", requires_typed_yes=False, confirm_word=None)
    b = make_bridge({"fmt": [("interrupt", blocked)]})
    b.send("fmt")
    _, appr = wait_for(b, "approval")
    check(appr["kind"] == "blocked", "blocked kind classified")
    res = b.decide_typed_deny()
    check(res["decision"] == {"approved": False, "aborted": False, "typed_yes": False}, "blocked close decision")
    wait_for(b, "turn_done")


def scenario_shutdown_fallback() -> None:
    print("shutdown fallback deny")
    payload = {"type": "email_approval", "tool_call_id": "c1", "action": "send_email", "to": "a@b.c", "subject": "s", "body": "b"}
    b = make_bridge({"mail": [("interrupt", payload)]})
    b.send("mail")
    wait_for(b, "approval")
    b.shutdown()
    time.sleep(0.2)
    check(b._exiting is True, "shutdown marks exiting")
    check(b._graph.resumes == [], "no resume after shutdown")
    check(b._approval_future is None, "pending approval released on shutdown")
    check(b.send("again")["ok"] is False, "no new turns accepted after shutdown")


def main() -> int:
    try:
        scenario_plain_chat()
        scenario_chat_management()
        scenario_streaming()
        scenario_thread_isolation()
        scenario_email_approve()
        scenario_email_reject_abort()
        scenario_fs_menu_allow_session()
        scenario_fs_edit_and_abort()
        scenario_fs_deny_and_escape()
        scenario_typed_and_blocked()
        scenario_shutdown_fallback()
    finally:
        shutil.rmtree(_TMP_ROOT, ignore_errors=True)
    print("\nAll desktop bridge smoke tests passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
