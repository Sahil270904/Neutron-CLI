"""Neutron interactive CLI.

Usage:
    python cli.py                         # chat (persistent thread "main")
    python cli.py --thread work           # use a different thread
    python cli.py --ingest data/inbox     # ingest docs then exit
    python cli.py --ingest file.pdf --force
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import uuid
from typing import Any

import bcrypt
from langchain_core.messages import HumanMessage
from langgraph.types import Command
from rich.cells import cell_len
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text
from sqlalchemy import select

from app import __version__
from app.agent.graph import open_neutron_graph
from app.agent.runner import iter_turn
from app.config import get_settings
from app.db.init_db import init_database
from app.db.models import User
from app.db.session import session_scope
from app.rag.ingest import ingest_path
from app.tools.fs_permissions import (
    SESSION_ALLOWLIST,
    build_fs_permission_payload,
    is_fs_tool,
)
from app.ui.brand import render_wordmark
from app.ui.menu import MenuOption, is_interactive, select_option

console = Console()
HELP = (
    "Commands:\n"
    "  /new   start a fresh conversation thread\n"
    "  /exit  quit\n"
    "Otherwise just type a request, e.g.:\n"
    '  "Send an email to Rahul about the launch delay"\n'
    '  "List the files in D:\\Work"'
)


def _preview(value: Any, limit: int = 180) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_node_event(event: dict[str, Any]) -> None:
    node, data = event.get("node"), event.get("data") or {}
    if node == "agent":
        for tc in data.get("tool_calls", []):
            console.print(Text(f"  → {tc.get('name')}({_preview(tc.get('args'), 220)})", style="dim"))
    elif node == "tools":
        for result in data.get("results", []):
            name = result.get("name") or "tool"
            status = result.get("status") or "success"
            content = result.get("content") or ""
            style = "green" if status == "success" else "red"
            if name == "send_email":
                console.print(Panel(Text(content), title="send_email", border_style=style))
            elif is_fs_tool(name):
                console.print(Panel(Text(content), title=name, border_style=style))
            elif name == "browser_screenshot":
                console.print(Text(f"  ← {name}: screenshot captured ({len(content):,} chars of JSON)", style=style))
            else:
                console.print(Text(f"  ← {name}: {_preview(content, 400)}", style=style))

def _fs_panel(payload: dict[str, Any]) -> None:
    action = payload.get("action") or "FS_ACTION"
    lines = [f"Action:  {action}"]
    labels = payload.get("path_labels") or []
    for idx, path in enumerate(payload.get("paths") or []):
        label = labels[idx] if idx < len(labels) else "Path"
        lines.append(f"{label + ':':<8} {path}")
    preview = payload.get("preview")
    if preview:
        lines.append("")
        lines.append(str(preview))
    warnings = payload.get("warnings") or []
    if warnings:
        lines.append("")
        for warning in warnings:
            lines.append(f"! {warning}")
    console.print(
        Panel(
            Text("\n".join(lines)),
            title=f"Permission required — {action}",
            border_style="red" if action == "DELETE" else "yellow",
        )
    )


def _tool_panel(payload: dict[str, Any]) -> None:
    """Panel for non-filesystem gated tools (run_code, browser_click, browser_type)."""
    action = payload.get("action") or "TOOL"
    lines = list(payload.get("summary") or [])
    preview = payload.get("preview")
    if preview:
        lines.append("")
        lines.append(str(preview))
    warnings = payload.get("warnings") or []
    if warnings:
        lines.append("")
        for warning in warnings:
            lines.append(f"! {warning}")
    console.print(
        Panel(
            Text("\n".join(lines)),
            title=f"Permission required — {action}",
            border_style="red" if action == "RUN_CODE" else "yellow",
        )
    )


def _edit_fs_payload(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Ask for replacement path(s); return a rebuilt payload, or None to abort."""
    fields = list(payload.get("edit_fields") or [])
    current = dict(payload.get("tool_args") or {})
    if not fields:
        return None
    updated = dict(current)
    for field in fields:
        cur = str(current.get(field) or "")
        if len(fields) == 1:
            new = Prompt.ask(f"New {field} (Enter to abort and rephrase)", default="").strip()
            if not new:
                return None
        else:
            new = Prompt.ask(f"New {field}", default=cur).strip() or cur
        updated[field] = new
    return build_fs_permission_payload(
        tool=payload.get("tool") or "",
        args=updated,
        tool_call_id=str(payload.get("tool_call_id") or ""),
    )


def _fs_menu_options(current: dict[str, Any]) -> list[MenuOption]:
    action = str(current.get("action") or "FS_ACTION")
    scope = current.get("scope_folder")
    options = [MenuOption("Yes, allow once", "y")]
    if current.get("can_allow_session") and scope:
        options.append(
            MenuOption(
                f"Yes, allow {action} inside {scope} for this session",
                "a",
                hint="resets on exit · never for DELETE",
            )
        )
    elif current.get("can_allow_session"):
        options.append(
            MenuOption(
                f"Yes, allow {current.get('tool') or action} for this session",
                "a",
                hint="resets on exit",
            )
        )
    if current.get("edit_fields"):
        options.append(MenuOption("Edit target path", "e"))
    options.append(MenuOption("No, deny", "n"))
    return options


def _ask_fs_choice(current: dict[str, Any]) -> str | None:
    """Return 'y' | 'a' | 'e' | 'n', or None if cancelled (Esc / Ctrl+C)."""
    if is_interactive():
        try:
            choice = select_option(
                _fs_menu_options(current),
                question="Do you want to proceed?",
                console=console,
                accent="cyan",
            )
        except KeyboardInterrupt:
            return None
        echo = {
            "y": "✓ Allowed once",
            "a": (
                f"✓ Allowed for this session in {current.get('scope_folder')}"
                if current.get("scope_folder")
                else f"✓ {current.get('tool') or current.get('action')} allowed for this session"
            ),
            "e": "✎ Editing target path",
            "n": "✗ Denied",
            None: "✗ Cancelled",
        }.get(choice, "")
        if echo:
            console.print(Text(f"  {echo}", style="dim"))
        return choice  # None on Esc

    can_allow_session = bool(current.get("can_allow_session")) and (
        current.get("scope_folder") or not current.get("edit_fields")
    )
    choices = ["y", "e", "n"] + (["a"] if can_allow_session else [])
    try:
        return Prompt.ask(
            "[y] allow once  [a] allow for session  [e] edit path / abort  [n] deny"
            if can_allow_session
            else "[y] allow once  [e] edit path / abort  [n] deny",
            choices=choices,
            default="n",
            show_choices=False,
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return None


def _ask_typed_yes(payload: dict[str, Any]) -> str | None:
    """DESTRUCTIVE guardrail calls require typing YES exactly. Returns 'y' or None."""
    word = str(payload.get("confirm_word") or "YES")
    console.print(
        Text(
            f"Type {word} (exactly) to approve this DESTRUCTIVE action, anything else denies:",
            style="bold red",
        )
    )
    try:
        answer = input("> ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return "y" if answer == word else None


def ask_fs_permission(payload: dict[str, Any]) -> dict[str, Any]:
    """Claude Code / Antigravity-style terminal permission gate for filesystem tools."""
    original_args = dict(payload.get("tool_args") or {})
    edited_args: dict[str, Any] | None = None
    current = payload

    for _ in range(10):  # bounded edit loop
        if current.get("type") == "tool_approval":
            _tool_panel(current)
        else:
            _fs_panel(current)
        if current.get("blocked"):
            console.print(Text(f"  ✗ Hard-blocked: {current['blocked']}", style="bold red"))
            return {"approved": False, "aborted": False, "typed_yes": False}
        if current.get("requires_typed_yes"):
            choice = _ask_typed_yes(current)
            if choice is None:
                console.print(Text("  ✗ Denied (typed confirmation missing)", style="dim"))
                return {"approved": False, "aborted": False, "typed_yes": False}
            return {"approved": True, "typed_yes": True}
        choice = _ask_fs_choice(current)

        if choice is None or choice == "n":
            return {"approved": False, "aborted": choice is None}
        if choice == "e":
            rebuilt = _edit_fs_payload(current)
            if rebuilt is None:
                return {"approved": False, "aborted": True}
            current = rebuilt
            # The final args are the rebuilt tool args (paths edited, rest unchanged).
            edited_args = {k: v for k, v in (current.get("tool_args") or {}).items() if original_args.get(k) != v}
            continue

        decision: dict[str, Any] = {"approved": True}
        if edited_args:
            decision["edited_args"] = edited_args
        if choice == "a":
            decision["allow_session"] = True
            if current.get("scope_folder"):
                decision["scope_folder"] = current.get("scope_folder")
                console.print(
                    Text(
                        f"Session rule added: {current.get('action')} inside {current.get('scope_folder')} "
                        "(this CLI session only; resets on exit; never applies to DELETE).",
                        style="cyan",
                    )
                )
            else:
                console.print(
                    Text(
                        f"Session rule added: {current.get('tool') or current.get('action')} allowed "
                        "(this CLI session only; resets on exit).",
                        style="cyan",
                    )
                )
        return decision

    return {"approved": False, "aborted": True}


def ask_approval(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("type") == "fs_permission":
        return ask_fs_permission(payload)
    if payload.get("type") == "tool_approval":
        return ask_fs_permission(payload)

    lines = [f"Action:  {payload.get('action', 'send_email')}", f"To:      {payload.get('to')}"]
    if payload.get("cc"):
        lines.append(f"Cc:      {payload['cc']}")
    lines += [f"Subject: {payload.get('subject')}", "", str(payload.get("body") or "")]
    console.print(
        Panel(Text("\n".join(lines)), title="Approval required — send this email?", border_style="yellow")
    )

    options = [
        MenuOption("Yes, send this email", "y"),
        MenuOption("No, reject", "n"),
    ]
    if is_interactive():
        try:
            choice = select_option(
                options,
                question="Send this email?",
                console=console,
                accent="cyan",
            )
        except KeyboardInterrupt:
            choice = None
        console.print(
            Text(
                "  ✓ Sending" if choice == "y" else "  ✗ Not sent",
                style="dim",
            )
        )
        if choice is None:
            return {"approved": False, "feedback": "User aborted the approval prompt."}
    else:
        try:
            choice = Prompt.ask("Send this email?", choices=["y", "n"], default="n")
        except (EOFError, KeyboardInterrupt):
            return {"approved": False, "feedback": "User aborted the approval prompt."}

    if choice == "y":
        return {"approved": True}
    try:
        feedback = Prompt.ask("Feedback for Neutron (optional, Enter to skip)", default="")
    except (EOFError, KeyboardInterrupt):
        return {"approved": False, "feedback": "User aborted the approval prompt."}
    return {"approved": False, "feedback": feedback.strip() or None}


def run_until_pause(graph: Any, thread_id: str, graph_input: Any) -> None:
    """Run the graph, handling any number of approval interrupts, until a final reply."""
    while True:
        pending = final = None
        for event in iter_turn(graph, thread_id, graph_input):
            if event["type"] == "node":
                render_node_event(event)
            elif event["type"] == "interrupt":
                pending = event["payload"]
            elif event["type"] == "final":
                final = event["reply"]
        if pending is not None:
            graph_input = Command(resume=ask_approval(pending))
            continue
        if final:
            console.print(Panel(Markdown(final), title="Neutron", border_style="cyan"))
        return


def _print_error(exc: Exception) -> None:
    text = str(exc)
    low = text.lower()
    if "401" in text or "unauthorized" in low or "authentication" in low:
        console.print(Text("LLM authentication failed — check the provider credentials in .env.", style="bold red"))
    elif ("127.0.0.1:3456" in text or "localhost:3456" in text) and (
        "refused" in low or "10061" in text or "failed" in low
    ):
        console.print(
            Text(
                "LLM proxy not running on 127.0.0.1:3456 — start the local AgentRouter proxy "
                "(scheduled task 'ClaudeAgentRouterProxy' or ~/.claude/agentrouter-proxy/launcher.pyw), then retry.",
                style="bold red",
            )
        )
    elif any(k in low for k in ("getaddrinfo", "could not translate host name", "connection refused", "connection timed out")):
        console.print(Text("Database unreachable — check your network connection and DATABASE_URL in .env.", style="bold red"))
    elif "content-blocked" in low:
        console.print(
            Text(
                "Your LLM gateway (AgentRouter) blocked this message with its content filter, "
                "even after Neutron retried with a rephrased version. It trips on certain short "
                "phrasings (e.g. 'send an email to rahul', while 'Send an email to Rahul about "
                "the launch delay' works). Try rephrasing with a topic.",
                style="bold red",
            )
        )
    console.print(Text(f"Error: {text}", style="bold red"))


def _print_welcome(s: Any) -> None:
    banner = Text()
    banner.append("Neutron", style="bold cyan")
    banner.append(f" v{__version__}\n", style="bold")
    banner.append(f"{s.llm_model} · API Usage Billing\n", style="dim")
    banner.append("Commands: /help, /new (new thread), /exit")

    # NEUTRON wordmark branding on the left of the welcome text. The text column
    # wraps to whatever width remains, so the wordmark stays to the left of the
    # text on any terminal (stacked above the text only on very narrow ones).
    mark = render_wordmark()
    mark_w = max(cell_len(line) for line in mark.plain.splitlines())
    gap = 3
    if console.width >= mark_w + gap + 24:
        layout = Table.grid(padding=(0, gap))
        layout.add_column(justify="left", vertical="middle", no_wrap=True)
        layout.add_column(justify="left", vertical="middle")
        layout.add_row(mark, banner)
        console.print(Panel(layout, border_style="cyan"))
        return

    layout = Table.grid(padding=(0, 0))
    layout.add_column(justify="left")
    layout.add_row(mark)
    layout.add_row(banner)
    console.print(Panel(layout, border_style="cyan"))


def require_secret_word() -> str:
    """Invite-only login gate: ask for the secret word on every start (no saved sessions)."""
    try:
        entered = getpass.getpass("What's the secrete word master: ")
    except (EOFError, KeyboardInterrupt):
        print("\nAccess denied.")
        sys.exit(1)

    entered_bytes = entered.encode("utf-8")
    with session_scope() as session:
        active_users = [
            (user.username, user.secret_hash)
            for user in session.scalars(select(User).where(User.is_active.is_(True)))
        ]

    for username, secret_hash in active_users:
        try:
            if bcrypt.checkpw(entered_bytes, secret_hash.encode("utf-8")):
                return username
        except ValueError:
            continue

    print("Access denied.")
    sys.exit(1)


def _cleanup_session() -> None:
    """Session allowlists are in-memory only; reset on exit. Close browser sessions."""
    SESSION_ALLOWLIST.clear()
    try:
        from app.tools.browser_control.session import get_manager as _browser_manager

        _browser_manager().close_all()
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Neutron interactive CLI")
    parser.add_argument("--thread", default="main", help="Conversation thread id (default: main)")
    parser.add_argument(
        "--ingest", nargs="+", metavar="PATH", help="Ingest file(s)/folder(s) into the RAG knowledge base and exit"
    )
    parser.add_argument("--force", action="store_true", help="Re-ingest already ingested files")
    args = parser.parse_args()

    try:
        init_database()
    except Exception as exc:
        _print_error(exc)
        console.print(
            Text("Could not reach the database. Check your network and DATABASE_URL in .env, then try again.", style="yellow")
        )
        return 1

    # Invite-only gate: runs before the welcome banner and the agent loop, every start.
    require_secret_word()

    if args.ingest:
        styles = {"ingested": "green", "skipped": "yellow", "error": "red"}
        for raw_path in args.ingest:
            for result in ingest_path(raw_path, force=args.force):
                console.print(
                    Text(
                        f"[{result.status}] {result.source} — {result.chunks} chunks — {result.message}",
                        style=styles.get(result.status, "white"),
                    )
                )
        return 0

    thread_id = args.thread

    _print_welcome(get_settings())

    try:
        with open_neutron_graph() as graph:
            while True:
                try:
                    user_input = Prompt.ask("[bold green]You[/bold green]").strip()
                except (EOFError, KeyboardInterrupt):
                    console.print("\nBye.")
                    break

                if not user_input:
                    continue
                lowered = user_input.lower()
                if lowered in ("/exit", "/quit"):
                    console.print("Bye.")
                    break
                if lowered == "/help":
                    console.print(HELP)
                    continue
                if lowered == "/new":
                    thread_id = f"cli-{uuid.uuid4().hex[:8]}"
                    SESSION_ALLOWLIST.clear()
                    console.print(
                        Text(
                            f"Started new thread: {thread_id} (session rules cleared)",
                            style="cyan",
                        )
                    )
                    continue

                try:
                    run_until_pause(graph, thread_id, {"messages": [HumanMessage(content=user_input)]})
                except Exception as exc:  # keep the REPL alive on transient errors
                    _print_error(exc)
    except KeyboardInterrupt:
        console.print("\nBye.")
    finally:
        # Session allowlists are in-memory only; reset on exit.
        _cleanup_session()
    return 0


if __name__ == "__main__":
    sys.exit(main())
