"""Neutron FastAPI server.

Endpoints:
    GET  /health          liveness + current provider info
    POST /chat            run a turn; returns final reply or pending approval
    POST /chat/stream     same as /chat but streams SSE events
    POST /approve         approve / reject a pending email draft
    POST /ingest          upload + ingest documents into the RAG knowledge base

Run with:  uvicorn app.api.main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from app.agent.graph import build_graph
from app.agent.runner import iter_turn, make_config, pending_interrupt
from app.api.schemas import (
    ApproveRequest,
    ChatRequest,
    ChatResponse,
    IngestFileResult,
    IngestResponse,
)
from app.config import get_settings
from app.db.checkpointer import open_checkpointer
from app.db.init_db import init_database
from app.rag.ingest import ingest_file

logging.basicConfig(level=get_settings().log_level)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_database()
    stack = ExitStack()
    app.state.graph = build_graph(stack.enter_context(open_checkpointer()))
    app.state.lock = threading.Lock()
    app.state.stack = stack
    logger.info("Neutron API ready.")
    try:
        yield
    finally:
        stack.close()


app = FastAPI(title="Neutron", version="0.1.0", lifespan=lifespan)


def _events_to_response(thread_id: str, events: list[dict[str, Any]]) -> ChatResponse:
    pending = next((e["payload"] for e in reversed(events) if e["type"] == "interrupt"), None)
    if pending is not None:
        return ChatResponse(thread_id=thread_id, status="interrupted", pending_action=pending)
    reply = next((e["reply"] for e in reversed(events) if e["type"] == "final"), None)
    return ChatResponse(thread_id=thread_id, status="completed", reply=reply or "")


def _execute(
    state: Any, thread_id: str, graph_input: Any, *, require_pending: bool = False
) -> ChatResponse:
    """Run one graph turn under the global lock and convert events to a response."""
    try:
        with state.lock:
            if require_pending:
                snapshot = state.graph.get_state(make_config(thread_id))
                if pending_interrupt(snapshot) is None:
                    raise HTTPException(status_code=409, detail="No pending approval for this thread.")
            events = list(iter_turn(state.graph, thread_id, graph_input))
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Neutron turn failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _events_to_response(thread_id, events)


@app.get("/health")
def health() -> dict[str, Any]:
    s = get_settings()
    return {
        "status": "ok",
        "llm_provider": s.llm_provider,
        "llm_model": s.llm_model,
        "email_mode": s.email_mode,
    }


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest, request: Request) -> ChatResponse:
    graph_input = {"messages": [HumanMessage(content=req.message)]}
    return _execute(request.app.state, req.thread_id, graph_input)


@app.post("/chat/stream")
def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    graph, lock = request.app.state.graph, request.app.state.lock
    graph_input = {"messages": [HumanMessage(content=req.message)]}

    def event_stream():
        with lock:
            try:
                for event in iter_turn(graph, req.thread_id, graph_input):
                    yield f"data: {json.dumps(event, default=str)}\n\n"
            except Exception as exc:
                logger.exception("Streaming turn failed")
                yield f"data: {json.dumps({'type': 'error', 'message': str(exc)})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/approve", response_model=ChatResponse)
def approve(req: ApproveRequest, request: Request) -> ChatResponse:
    decision: dict[str, Any] = {"approved": req.approved}
    if req.feedback:
        decision["feedback"] = req.feedback
    if req.edited_args:
        decision["edited_args"] = req.edited_args
    if req.allow_session:
        decision["allow_session"] = True
        decision["scope_folder"] = req.scope_folder
    if req.aborted:
        decision["aborted"] = True
    if req.typed_yes:
        decision["typed_yes"] = True
    return _execute(
        request.app.state, req.thread_id, Command(resume=decision), require_pending=True
    )


@app.post("/ingest", response_model=IngestResponse)
def ingest(files: list[UploadFile] = File(...), force: bool = Form(False)) -> IngestResponse:
    inbox = get_settings().inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    results: list[IngestFileResult] = []
    for upload in files:
        name = Path(upload.filename or "upload.txt").name
        dest = inbox / name
        try:
            dest.write_bytes(upload.file.read())
            result = ingest_file(dest, force=force)
            results.append(
                IngestFileResult(
                    file=name, status=result.status, chunks=result.chunks, message=result.message
                )
            )
        except Exception as exc:
            results.append(IngestFileResult(file=name, status="error", message=str(exc)))
    return IngestResponse(
        results=results,
        total_chunks=sum(r.chunks for r in results if r.status == "ingested"),
    )


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.api.main:app", host=settings.api_host, port=settings.api_port)
