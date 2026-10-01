"""AI Assistant API: /api/v1/ai/..."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ..auth import get_current_user
from ..database import SessionLocal
from .brains import ClaudeBrain, get_brain
from .config import get_ai_settings
from .context import AgentContext, build_context, credential_from_request
from .rag import get_retriever, parse_markdown, sections
from .service import AgentService, ConversationNotFound, collect
from .store import get_store

router = APIRouter(prefix="/v1/ai", tags=["ai"])
_ID = r"^[A-Za-z0-9_-]{1,64}$"


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, pattern=_ID)
    stream: bool | None = None


class DecisionIn(BaseModel):
    action_id: str = Field(pattern=_ID)
    approved: bool
    comment: str | None = Field(default=None, max_length=1000)  # the leave reason, or an approval comment
    leave_type: str | None = Field(default=None, max_length=20)
    cc_emails: list[str] | None = Field(default=None, max_length=25)  # leave only: the CC list as edited on the card


class PolicyIn(BaseModel):
    markdown: str = Field(min_length=20, max_length=200_000)


def _resolve(request: Request) -> AgentContext:
    db = SessionLocal()
    try:
        return build_context(db, get_current_user(request, db))
    finally:
        db.close()


async def _identity(request: Request) -> tuple[AgentContext, dict[str, str]]:
    if not get_ai_settings().enabled:
        raise HTTPException(404, "The AI assistant is disabled")
    ctx = await run_in_threadpool(_resolve, request)
    return ctx, credential_from_request(request)


def _wants_stream(request: Request, flag: bool | None) -> bool:
    return flag if flag is not None else "text/event-stream" in request.headers.get("accept", "")


def _sse(events) -> StreamingResponse:
    async def gen():
        async for ev in events:
            yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/chat")
async def chat(body: ChatIn, request: Request):
    """Send a message to the assistant. Streams server-sent events when asked (Accept: text/event-stream or stream=true)."""
    ctx, cred = await _identity(request)
    service = AgentService()
    if body.conversation_id:
        owner = get_store().owner_of(body.conversation_id)
        if owner is not None and owner != ctx.employee_id:
            raise HTTPException(404, "Conversation not found")
    events = service.chat(ctx, cred, body.message, body.conversation_id)
    return _sse(events) if _wants_stream(request, body.stream) else await collect(events)


@router.post("/chat/{conversation_id}/approval")
async def approval(conversation_id: str, body: DecisionIn, request: Request, stream: bool | None = None):
    """Approve or decline the action the assistant is waiting on; resumes the paused graph."""
    ctx, cred = await _identity(request)
    service = AgentService()
    try:
        state = await service.conversation(ctx, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    if not state["pending_action"] or state["pending_action"]["id"] != body.action_id:
        raise HTTPException(409, "This action is no longer waiting for approval")
    events = service.decide(ctx, cred, conversation_id, body.action_id, body.approved, body.comment, body.leave_type, body.cc_emails)
    return _sse(events) if _wants_stream(request, stream) else await collect(events)


@router.get("/conversations")
async def list_conversations(request: Request):
    ctx, _ = await _identity(request)
    return get_store().list_conversations(ctx.employee_id)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, request: Request):
    ctx, _ = await _identity(request)
    try:
        return await AgentService().conversation(ctx, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, request: Request):
    ctx, _ = await _identity(request)
    try:
        await AgentService().delete(ctx, conversation_id)
    except ConversationNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@router.get("/status")
async def status(request: Request):
    ctx, _ = await _identity(request)
    s = get_ai_settings()
    brain = get_brain()
    docs = await run_in_threadpool(lambda: get_retriever().documents())
    return {
        "brain": brain.name,
        "model": s.model if isinstance(brain, ClaudeBrain) else None,
        "tool_transport": s.tool_transport,
        "mcp": ("http " + s.mcp_url) if s.mcp_url else "in-process",
        "store": "postgresql" if s.store_url.startswith("postgresql") else "sqlite",
        "vector_store": "pgvector" if s.store_url.startswith("postgresql") else "sqlite (exact cosine)",
        "embeddings": get_retriever().embedder.name,
        "policy_documents": len(docs),
        "fault_injection": s.fault_injection or None,
        "role": ctx.role_label,
    }


# ---- policy library (the sources the assistant cites) -------------------------

def _doc_summary(d, country: str | None) -> dict:
    return {"id": d.id, "title": d.title, "version": d.version, "effective": d.effective, "countries": d.countries,
            "leave_types": d.leave_types, "source": d.source, "applies_to_me": "ALL" in d.countries or (country or "") in d.countries}


@router.get("/policies")
async def list_policies(request: Request):
    ctx, _ = await _identity(request)
    docs = await run_in_threadpool(lambda: get_retriever().documents())
    return [_doc_summary(d, ctx.country) for d in docs]


@router.get("/policies/{doc_id}")
async def get_policy(doc_id: str, request: Request):
    ctx, _ = await _identity(request)
    r = get_retriever()
    await run_in_threadpool(r.ensure_index)
    doc = r.store.get_doc(doc_id)
    if doc is None:
        raise HTTPException(404, "Policy document not found")
    preamble = doc.body.split("\n## ", 1)[0]
    return {**_doc_summary(doc, ctx.country), "preamble": re.sub(r"^# .*\n", "", preamble).strip(), "sections": sections(doc)}


def _require_hr(ctx: AgentContext) -> None:
    if not ctx.is_hr:
        raise HTTPException(403, "HR or Admin access required")


@router.put("/policies/{doc_id}")
async def upsert_policy(doc_id: str, body: PolicyIn, request: Request):
    """HR: add or replace a policy document (markdown with optional front matter), then reindex."""
    ctx, _ = await _identity(request)
    _require_hr(ctx)
    if not re.fullmatch(r"[a-z0-9-]{3,60}", doc_id):
        raise HTTPException(400, "Document id must be 3-60 lowercase letters, digits or dashes")
    doc = parse_markdown(body.markdown, "uploaded", doc_id)
    doc.id = doc_id
    if not sections(doc):
        raise HTTPException(400, "The document needs at least one '## ' section heading")
    r = get_retriever()
    r.store.upsert_doc(doc)
    result = await run_in_threadpool(r.reindex)
    return {"ok": True, "document": _doc_summary(doc, ctx.country), **result}


@router.delete("/policies/{doc_id}")
async def delete_policy(doc_id: str, request: Request):
    """HR: remove an uploaded document (a built-in document with the same id comes back)."""
    ctx, _ = await _identity(request)
    _require_hr(ctx)
    r = get_retriever()
    doc = r.store.get_doc(doc_id)
    if doc is None:
        raise HTTPException(404, "Policy document not found")
    if doc.source != "uploaded":
        raise HTTPException(400, "Built-in documents are managed in app/ai/policies; upload a replacement with the same id instead")
    r.store.delete_doc(doc_id)
    return {"ok": True, **(await run_in_threadpool(r.reindex))}


@router.post("/policies/reindex")
async def reindex(request: Request):
    ctx, _ = await _identity(request)
    _require_hr(ctx)
    return await run_in_threadpool(lambda: get_retriever().reindex(force=True))


# ---- observability (HR/Admin) ---------------------------------------------------

@router.get("/admin/runs")
async def recent_runs(request: Request, limit: int = 50):
    ctx, _ = await _identity(request)
    _require_hr(ctx)
    return get_store().recent_runs(min(limit, 200))


@router.get("/admin/metrics")
async def metrics(request: Request):
    ctx, _ = await _identity(request)
    _require_hr(ctx)
    return get_store().metrics()
