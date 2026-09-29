"""AI-side bookkeeping, stored apart from the LeaveDesk database (AI_STORE_URL).

- ai_conversations: per-employee conversation index (the messages themselves live in LangGraph checkpoints)
- ai_runs: one row per agent run for observability - intent, tools, errors, latency. No message text.
- ai_actions: executed write actions keyed by approval id, so a repeated approval never submits twice.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache

from sqlalchemy import JSON, Column, DateTime, Integer, MetaData, String, Table, create_engine, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from .config import get_ai_settings

metadata = MetaData()

conversations = Table(
    "ai_conversations", metadata,
    Column("id", String(64), primary_key=True),
    Column("employee_id", Integer, index=True, nullable=False),
    Column("title", String(200)),
    Column("status", String(30)),
    Column("created_at", DateTime),
    Column("updated_at", DateTime, index=True),
)
runs = Table(
    "ai_runs", metadata,
    Column("id", String(64), primary_key=True),
    Column("conversation_id", String(64), index=True),
    Column("employee_id", Integer, index=True),
    Column("role", String(20)),
    Column("kind", String(20)),  # chat | approval
    Column("brain", String(20)),
    Column("intent", String(40)),
    Column("status", String(30)),
    Column("tools", JSON),
    Column("tool_errors", Integer, default=0),
    Column("fallbacks", Integer, default=0),
    Column("duration_ms", Integer),
    Column("error", String(500)),
    Column("started_at", DateTime, index=True),
)
actions = Table(
    "ai_actions", metadata,
    Column("id", String(64), primary_key=True),
    Column("conversation_id", String(64)),
    Column("employee_id", Integer),
    Column("result", JSON),
    Column("created_at", DateTime),
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AIStore:
    def __init__(self, url: str):
        if url.startswith("postgresql://"):
            url = url.replace("postgresql://", "postgresql+psycopg://", 1)
        kwargs = {"connect_args": {"check_same_thread": False, "timeout": 30}} if url.startswith("sqlite") else {"pool_pre_ping": True}
        self.engine = create_engine(url, **kwargs)
        metadata.create_all(self.engine)

    # ---- conversations ---------------------------------------------------------
    def touch_conversation(self, conversation_id: str, employee_id: int, title: str | None, status: str) -> None:
        with self.engine.begin() as c:
            exists = c.execute(select(conversations.c.id).where(conversations.c.id == conversation_id)).first()
            if exists:
                c.execute(update(conversations).where(conversations.c.id == conversation_id).values(status=status, updated_at=_now()))
            else:
                c.execute(insert(conversations).values(id=conversation_id, employee_id=employee_id, title=(title or "New conversation")[:200],
                                                        status=status, created_at=_now(), updated_at=_now()))

    def owner_of(self, conversation_id: str) -> int | None:
        with self.engine.connect() as c:
            return c.execute(select(conversations.c.employee_id).where(conversations.c.id == conversation_id)).scalar()

    def list_conversations(self, employee_id: int, limit: int = 30) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(select(conversations).where(conversations.c.employee_id == employee_id)
                             .order_by(conversations.c.updated_at.desc()).limit(limit)).mappings().all()
        return [{**r, "created_at": r["created_at"].isoformat() + "Z", "updated_at": r["updated_at"].isoformat() + "Z"} for r in rows]

    def delete_conversation(self, conversation_id: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(conversations).where(conversations.c.id == conversation_id))

    # ---- runs --------------------------------------------------------------------
    def record_run(self, **row) -> None:
        row.setdefault("started_at", _now())
        if row.get("error"):
            row["error"] = str(row["error"])[:500]
        with self.engine.begin() as c:
            c.execute(insert(runs).values(**row))

    def recent_runs(self, limit: int = 50) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(select(runs).order_by(runs.c.started_at.desc()).limit(limit)).mappings().all()
        return [{**r, "started_at": r["started_at"].isoformat() + "Z"} for r in rows]

    def metrics(self) -> dict:
        with self.engine.connect() as c:
            total, avg_ms, errors, fallbacks = c.execute(
                select(func.count(), func.avg(runs.c.duration_ms), func.sum(runs.c.tool_errors), func.sum(runs.c.fallbacks))).one()
            by_status = dict(c.execute(select(runs.c.status, func.count()).group_by(runs.c.status)).all())
            by_intent = dict(c.execute(select(runs.c.intent, func.count()).group_by(runs.c.intent)).all())
            tool_rows = c.execute(select(runs.c.tools)).scalars().all()
        tool_counts: dict[str, int] = {}
        for tools in tool_rows:
            for t in (json.loads(tools) if isinstance(tools, str) else tools) or []:
                tool_counts[t] = tool_counts.get(t, 0) + 1
        return {"runs": total, "avg_duration_ms": round(avg_ms or 0), "tool_errors": errors or 0, "fallbacks": fallbacks or 0,
                "by_status": by_status, "by_intent": by_intent, "tool_calls": dict(sorted(tool_counts.items(), key=lambda x: -x[1]))}

    # ---- actions -----------------------------------------------------------------
    def executed_action(self, action_id: str) -> dict | None:
        with self.engine.connect() as c:
            return c.execute(select(actions.c.result).where(actions.c.id == action_id)).scalar()

    def save_action(self, action_id: str, conversation_id: str, employee_id: int, result: dict) -> None:
        try:
            with self.engine.begin() as c:
                c.execute(insert(actions).values(id=action_id, conversation_id=conversation_id, employee_id=employee_id,
                                                 result=json.loads(json.dumps(result, default=str)), created_at=_now()))
        except IntegrityError:
            pass


@lru_cache
def get_store() -> AIStore:
    return AIStore(get_ai_settings().store_url)
