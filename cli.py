"""Neutron interactive CLI.

Usage:
    python cli.py                         # chat (persistent thread "main")
    python cli.py --thread work           # use a different thread
    python cli.py --ingest data/inbox     # ingest docs then exit
    python cli.py --ingest file.pdf --force
"""

from __future__ import annotations

import argparse
import sys
import uuid
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.types import Command
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Prompt
from rich.text import Text

from app.agent.graph import open_neutron_graph
from app.agent.runner import iter_turn
from app.config import get_settings
from app.db.init_db import init_database
from app.rag.ingest import ingest_path

console = Console()
HELP = (
    "Commands:\n"
    "  /new   start a fresh conversation thread\n"
    "  /exit  quit\n"
    "Otherwise just type a request, e.g.:\n"
    '  "Send an email to Rahul about the launch delay"'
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
            else:
                console.print(Text(f"  ← {name}: {_preview(content)}", style=style))


def ask_approval(payload: dict[str, Any]) -> dict[str, Any]:
    lines = [f"Action:  {payload.get('action', 'send_email')}", f"To:      {payload.get('to')}"]
    if payload.get("cc"):
        lines.append(f"Cc:      {payload['cc']}")
    lines += [f"Subject: {payload.get('subject')}", "", str(payload.get("body") or "")]
    console.print(
        Panel(Text("\n".join(lines)), title="Approval required — send this email?", border_style="yellow")
    )
    try:
        if Prompt.ask("Send this email?", choices=["y", "n"], default="n") == "y":
            return {"approved": True}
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
    elif "content-blocked" in low:
        console.print(
            Text(
                "Your LLM gateway (AgentRouter) blocked this message with its content filter. "
                "It trips on certain short phrasings (e.g. 'send an email to rahul' is blocked, "
                "while 'Send an email to Rahul about the launch delay' works). Try rephrasing with a topic.",
                style="bold red",
            )
        )
    console.print(Text(f"Error: {text}", style="bold red"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Neutron interactive CLI")
    parser.add_argument("--thread", default="main", help="Conversation thread id (default: main)")
    parser.add_argument(
        "--ingest", nargs="+", metavar="PATH", help="Ingest file(s)/folder(s) into the RAG knowledge base and exit"
    )
    parser.add_argument("--force", action="store_true", help="Re-ingest already ingested files")
    args = parser.parse_args()

    init_database()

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
    s = get_settings()
    banner = Text()
    banner.append("Neutron", style="bold cyan")
    banner.append(" — personal AI assistant\n", style="bold")
    banner.append(f"provider={s.llm_provider}/{s.llm_model}   email_mode={s.email_mode}   thread={thread_id}\n")
    banner.append("Commands: /help, /new (new thread), /exit")
    console.print(Panel(banner, border_style="cyan"))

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
                    console.print(Text(f"Started new thread: {thread_id}", style="cyan"))
                    continue

                try:
                    run_until_pause(graph, thread_id, {"messages": [HumanMessage(content=user_input)]})
                except Exception as exc:  # keep the REPL alive on transient errors
                    _print_error(exc)
    except KeyboardInterrupt:
        console.print("\nBye.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
