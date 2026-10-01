"""Runs the agent graph for the API: checkpointing, streaming events, approvals and run logging.

Conversation state (messages, memory, a paused approval) lives in LangGraph checkpoints keyed by
thread id `emp<employee id>:<conversation id>`, so one employee can never load another's thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections import defaultdict
from typing import AsyncIterator

from langgraph.types import Command

from .brains import get_brain
from .config import get_ai_settings
from .context import AgentContext
from .graph import AgentRuntime, build_graph, now_iso, turn_input
from .store import get_store
from .tools import ToolExecutor, parse_faults

logger = logging.getLogger(__name__)

_BUILDER = build_graph()
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
_memory_saver = None

YES = re.compile(r"^\s*(yes|yep|yeah|yup|sure|ok(ay)?|confirm(ed)?|submit( it)?|go ahead|do it|please do|proceed|sounds good)\b[\s!.]*$", re.I)
NO = re.compile(r"^\s*(no|nope|nah|stop|don'?t|do not|never ?mind|not now|abort|leave it)\b[\s!.]*$", re.I)


class ConversationNotFound(Exception):
    pass


def thread_id(ctx: AgentContext, conversation_id: str) -> str:
    return f"emp{ctx.employee_id}:{conversation_id}"


@contextlib.asynccontextmanager
async def checkpointer():
    s = get_ai_settings()
    if s.store_url.startswith("postgresql"):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver  # optional: langgraph-checkpoint-postgres

        async with AsyncPostgresSaver.from_conn_string(s.store_url.replace("postgresql+psycopg://", "postgresql://")) as saver:
            await saver.setup()
            yield saver
    elif s.store_url == "memory":
        global _memory_saver
        from langgraph.checkpoint.memory import InMemorySaver

        _memory_saver = _memory_saver or InMemorySaver()
        yield _memory_saver
    else:
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(s.sqlite_path or "ai_store.db") as saver:
            yield saver


def _runtime(ctx: AgentContext, credential: dict[str, str], conversation_id: str, faults: dict | None, brain_kind: str | None) -> AgentRuntime:
    s = get_ai_settings()
    store = get_store()
    fault_map = faults if faults is not None else (parse_faults(s.fault_injection) if _dev() else {})
    return AgentRuntime(
        ctx=ctx,
        brain=get_brain(brain_kind),
        executor=ToolExecutor(credential, faults=fault_map, transport=s.tool_transport),
        settings=s,
        claim_action=store.executed_action,
        save_action=lambda action_id, result: store.save_action(action_id, conversation_id, ctx.employee_id, result),
    )


def _dev() -> bool:
    from ..config import get_settings

    return get_settings().auth_mode == "dev"


def _pending_approval(snapshot) -> dict | None:
    for task in snapshot.tasks or ():
        for intr in task.interrupts or ():
            if isinstance(intr.value, dict) and intr.value.get("type") == "approval":
                return intr.value["action"]
    return None


def _user_message(text: str) -> dict:
    return {"id": uuid.uuid4().hex[:12], "role": "user", "content": text.strip(), "ts": now_iso()}


class AgentService:
    """Entry points used by the API router and the evaluation harness."""

    def __init__(self, brain: str | None = None, faults: dict | None = None):
        self.brain_kind = brain
        self.faults = faults

    async def chat(self, ctx: AgentContext, credential: dict[str, str], message: str, conversation_id: str | None = None) -> AsyncIterator[dict]:
        conversation_id = conversation_id or uuid.uuid4().hex[:16]
        self._check_owner(ctx, conversation_id, allow_new=True)
        async with _locks[thread_id(ctx, conversation_id)], checkpointer() as saver:
            graph = _BUILDER.compile(checkpointer=saver)
            config = {"configurable": {"thread_id": thread_id(ctx, conversation_id)}}
            runtime = _runtime(ctx, credential, conversation_id, self.faults, self.brain_kind)
            pending = _pending_approval(await graph.aget_state(config))
            user_msg = _user_message(message)
            if pending:
                decision = True if YES.match(message) else False if NO.match(message) else None
                if decision is not None:
                    cmd = Command(resume={"approved": decision, "action_id": pending["id"], "via": "chat"}, update={"messages": [user_msg]})
                    async for ev in self._run(graph, cmd, config, runtime, ctx, conversation_id, "approval"):
                        yield ev
                    return
                # Something else entirely: the pending action is dropped, never executed.
                async for _ in self._run(graph, Command(resume={"superseded": True}), config, runtime, ctx, conversation_id, "approval", quiet=True):
                    pass
            get_store().touch_conversation(conversation_id, ctx.employee_id, message, "running")
            async for ev in self._run(graph, turn_input(user_msg, uuid.uuid4().hex[:12]), config, runtime, ctx, conversation_id, "chat"):
                yield ev

    async def decide(self, ctx: AgentContext, credential: dict[str, str], conversation_id: str, action_id: str, approved: bool,
                     comment: str | None = None, leave_type: str | None = None, cc_emails: list[str] | None = None) -> AsyncIterator[dict]:
        self._check_owner(ctx, conversation_id)
        async with _locks[thread_id(ctx, conversation_id)], checkpointer() as saver:
            graph = _BUILDER.compile(checkpointer=saver)
            config = {"configurable": {"thread_id": thread_id(ctx, conversation_id)}}
            pending = _pending_approval(await graph.aget_state(config))
            if not pending or pending["id"] != action_id:
                raise ConversationNotFound("There is no pending action with that id (it may already have been handled)")
            runtime = _runtime(ctx, credential, conversation_id, self.faults, self.brain_kind)
            label = pending["confirm_label"] if approved else pending["cancel_label"]
            cmd = Command(resume={"approved": approved, "action_id": action_id, "comment": comment, "leave_type": leave_type,
                                  "cc_emails": cc_emails, "via": "button"},
                          update={"messages": [{**_user_message(label), "kind": "decision"}]})
            async for ev in self._run(graph, cmd, config, runtime, ctx, conversation_id, "approval"):
                yield ev

    async def _run(self, graph, inp, config, runtime: AgentRuntime, ctx: AgentContext, conversation_id: str, kind: str,
                   quiet: bool = False) -> AsyncIterator[dict]:
        run_id = inp.get("run_id") if isinstance(inp, dict) else uuid.uuid4().hex[:12]
        started = time.perf_counter()
        if not quiet:
            yield {"event": "run", "data": {"run_id": run_id, "conversation_id": conversation_id, "brain": runtime.brain.name}}
        approval, error = None, None
        try:
            async for mode, chunk in graph.astream(inp, config, context=runtime, stream_mode=["custom", "updates"], durability="sync"):
                if quiet:
                    continue
                if mode == "custom":
                    yield chunk
                    continue
                for node, update in chunk.items():
                    if node == "__interrupt__":
                        approval = update[0].value.get("action")
                    elif isinstance(update, dict):
                        for m in update.get("messages") or []:
                            if m.get("role") == "assistant":
                                yield {"event": "message", "data": m}
        except Exception as exc:
            logger.exception("Agent run failed")
            error = exc
            if not quiet:
                yield {"event": "error", "data": {"message": "The assistant hit an unexpected error. Nothing was changed. Please try again."}}
        state = (await graph.aget_state(config)).values
        status = "awaiting_approval" if approval else ("failed" if error else state.get("status", "completed"))
        if approval and not quiet:
            yield {"event": "approval", "data": approval}
        get_store().touch_conversation(conversation_id, ctx.employee_id, None, status)
        results = state.get("results") or []
        trace = state.get("trace") or []
        try:
            get_store().record_run(
                id=uuid.uuid4().hex[:16], conversation_id=conversation_id, employee_id=ctx.employee_id, role=ctx.role_label, kind=kind,
                brain=runtime.brain.name, intent=(state.get("intent") or {}).get("type"), status=status,
                tools=[r["tool"] for r in results], tool_errors=sum(1 for r in results if not r["ok"]),
                fallbacks=sum(1 for e in trace if e.get("fallback") or e.get("node") == "fallback"),
                duration_ms=int((time.perf_counter() - started) * 1000), error=repr(error) if error else None,
            )
        except Exception:
            logger.exception("Could not record agent run")
        if not quiet:
            yield {"event": "done", "data": {"status": status, "conversation_id": conversation_id, "run_id": run_id}}

    # ---- reads ---------------------------------------------------------------

    def _check_owner(self, ctx: AgentContext, conversation_id: str, allow_new: bool = False) -> None:
        owner = get_store().owner_of(conversation_id)
        if owner is None and allow_new:
            return
        if owner != ctx.employee_id:
            raise ConversationNotFound("Conversation not found")

    async def conversation(self, ctx: AgentContext, conversation_id: str) -> dict:
        self._check_owner(ctx, conversation_id)
        async with checkpointer() as saver:
            graph = _BUILDER.compile(checkpointer=saver)
            snap = await graph.aget_state({"configurable": {"thread_id": thread_id(ctx, conversation_id)}})
        values = snap.values or {}
        pending = _pending_approval(snap)
        return {"id": conversation_id, "messages": values.get("messages") or [], "pending_action": pending,
                "status": "awaiting_approval" if pending else values.get("status", "completed")}

    async def state(self, ctx: AgentContext, conversation_id: str) -> dict:
        """Full checkpointed state (tool calls with arguments, observations) - for evaluations and tests."""
        self._check_owner(ctx, conversation_id)
        async with checkpointer() as saver:
            graph = _BUILDER.compile(checkpointer=saver)
            return (await graph.aget_state({"configurable": {"thread_id": thread_id(ctx, conversation_id)}})).values or {}

    async def delete(self, ctx: AgentContext, conversation_id: str) -> None:
        self._check_owner(ctx, conversation_id)
        async with checkpointer() as saver:
            with contextlib.suppress(Exception):
                await saver.adelete_thread(thread_id(ctx, conversation_id))
        get_store().delete_conversation(conversation_id)


async def collect(events: AsyncIterator[dict]) -> dict:
    """Drain a run into one JSON response (non-streaming API and evaluations)."""
    out = {"messages": [], "trace": [], "approval": None, "status": None, "conversation_id": None, "run_id": None, "error": None, "tokens": 0}
    trace: dict[str, dict] = {}
    async for ev in events:
        e, d = ev["event"], ev["data"]
        if e == "run":
            out["conversation_id"], out["run_id"], out["brain"] = d["conversation_id"], d["run_id"], d.get("brain")
        elif e == "trace":
            trace[d["id"]] = d
        elif e == "token":
            out["tokens"] += 1
        elif e == "message":
            out["messages"].append(d)
        elif e == "approval":
            out["approval"] = d
        elif e == "error":
            out["error"] = d["message"]
        elif e == "done":
            out["status"] = d["status"]
            out["conversation_id"] = d["conversation_id"]
    out["trace"] = list(trace.values())
    return out
