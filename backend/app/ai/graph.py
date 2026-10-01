"""The LeaveDesk agent as a LangGraph state graph.

    START → context → intent → planner ─┬─ clarify ─────────────────────────────→ END
                                        ├─ respond ─────────────────────────────→ END
                                        └─ select ⇄ execute_tools
                                              ↓
                                           analyze ─┬─ select        (need more information)
                                                    ├─ clarify       (ambiguous: which request? which person?)
                                                    ├─ respond       (read-only answer)
                                                    └─ prepare_action → human_approval (interrupt)
                                                                          ├─ execute_action → verify → respond
                                                                          ├─ respond       (declined)
                                                                          └─ END           (superseded)

Trace events (node, tool, status, short result, duration - never model reasoning) are streamed
through LangGraph's custom stream and kept in state so the UI can show them later.
"""

from __future__ import annotations

import operator
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from .brains import ClaudeBrain, cited_sources
from .config import AISettings
from .context import AgentContext
from .nlu import describe
from ..schemas import LEAVE_MAX_CC, LEAVE_REASON_MIN_LENGTH
from .nlu import EMAIL
from .planning import NEED_LABELS, analyze_results, plan, prepare_action, reason_ok, required_needs, rule_calls
from .respond import cards_for, suggestions_for
from .tools import REGISTRY, ToolExecutor, compact_for_llm


class AgentState(TypedDict, total=False):
    # Conversation-level (kept across turns by the checkpointer)
    messages: Annotated[list[dict], operator.add]
    slots: dict
    pending_clarification: dict | None
    # Turn-level (reset by the service at the start of each turn)
    run_id: str
    user_message: str
    intent: dict | None
    plan: list[dict]
    pending_calls: list[dict]
    results: list[dict]
    observations: dict
    llm_transcript: list | None
    iteration: int
    route: str
    clarify: dict | None
    pending_action: dict | None
    decision: dict | None
    action_result: dict | None
    verification: dict | None
    trace: list[dict]
    status: str


@dataclass
class AgentRuntime:
    ctx: AgentContext
    brain: Any
    executor: ToolExecutor
    settings: AISettings
    claim_action: Any = None  # callable(action_id) -> stored result | None, for idempotent execution
    save_action: Any = None


def turn_input(message: dict, run_id: str) -> dict:
    return {
        "messages": [message], "user_message": message["content"], "run_id": run_id, "intent": None, "plan": [], "pending_calls": [],
        "results": [], "observations": {}, "llm_transcript": None, "iteration": 0, "route": "", "clarify": None, "pending_action": None,
        "decision": None, "action_result": None, "verification": None, "trace": [], "status": "running",
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def assistant_message(state: dict, content: str, kind: str, **extra) -> dict:
    return {"id": uuid.uuid4().hex[:12], "role": "assistant", "content": content, "kind": kind, "ts": now_iso(),
            "run_id": state.get("run_id"), **extra}


class Trace:
    """Collects this turn's trace events and streams each one as it changes."""

    def __init__(self, state: dict):
        self.events = list(state.get("trace") or [])
        self._write = get_stream_writer()

    def _emit(self, ev: dict) -> None:
        try:
            self._write({"event": "trace", "data": ev})
        except Exception:  # no stream consumer (e.g. invoke)
            pass

    def start(self, node: str, label: str, tool: str | None = None, **extra) -> dict:
        ev = {"id": uuid.uuid4().hex[:10], "node": node, "label": label, "tool": tool, "status": "running", "summary": "",
              "started": time.perf_counter(), "ts": now_iso(), **extra}
        self.events.append(ev)
        self._emit({k: v for k, v in ev.items() if k != "started"})
        return ev

    def end(self, ev: dict, status: str = "ok", summary: str = "", duration_ms: int | None = None, **extra) -> None:
        started = ev.pop("started", time.perf_counter())
        ev.update(status=status, summary=summary, duration_ms=duration_ms if duration_ms is not None else int((time.perf_counter() - started) * 1000), **extra)
        self._emit(ev)

    def note(self, node: str, label: str, summary: str, status: str = "ok", **extra) -> None:
        self.end(self.start(node, label, **extra), status, summary)

    def event(self, ev: dict) -> None:
        self._emit(ev)


def _brain_notes(runtime: Runtime[AgentRuntime], tr: Trace) -> None:
    brain = runtime.context.brain
    for note in getattr(brain, "notes", [])[:]:
        tr.note("fallback", "Fallback", note, status="warning")
    if hasattr(brain, "notes"):
        brain.notes.clear()


# ---- nodes ----------------------------------------------------------------------

async def context_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    ctx = runtime.context.ctx
    tr = Trace(state)
    tr.note("context", "Employee context", f"{ctx.name} · {ctx.role_label} · {ctx.country or 'no country'} · today {ctx.today:%a %d %b}")
    return {"trace": tr.events}


async def intent_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    ev = tr.start("intent", "Intent analyzer")
    history = [{"role": m["role"], "content": m["content"]} for m in (state.get("messages") or [])[:-1]][-rt.settings.history_turns * 2:]
    memory = {"slots": state.get("slots") or {}, "pending_clarification": state.get("pending_clarification"), "history": history}
    intent = await rt.brain.analyze(state["user_message"], rt.ctx, memory)
    tr.end(ev, "ok", describe(intent), source=intent.get("source"))
    _brain_notes(runtime, tr)
    return {"intent": intent, "pending_clarification": None, "trace": tr.events}


async def planner_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    tr = Trace(state)
    ev = tr.start("planner", "Request planner")
    p = plan(state["intent"], runtime.context.ctx)
    if p["clarify"]:
        tr.end(ev, "ok", f"Missing information: {p['clarify']['missing']} — will ask")
        route = "clarify"
    elif not p["needs"]:
        tr.end(ev, "ok", "No LeaveDesk data needed")
        route = "respond"
    else:
        tr.end(ev, "ok", "Needs: " + ", ".join(n["label"].lower() for n in p["needs"]))
        route = "select"
    return {"plan": p["needs"], "clarify": p["clarify"], "iteration": 0, "route": route, "trace": tr.events}


async def select_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    ev = tr.start("select", "Tool selection")
    calls, transcript = await rt.brain.select_tools(state, rt.ctx)
    needs = [dict(n) for n in state["plan"]]
    if isinstance(rt.brain, ClaudeBrain) and not calls:
        # Claude has what it needs. Required steps still run; anything else it skipped was unnecessary.
        required = required_needs(state["intent"])
        calls = rule_calls({**state, "plan": needs}, rt.ctx, only={n["need"] for n in needs if n["status"] == "pending" and n["need"] in required})
        for n in needs:
            if n["status"] == "pending" and n["need"] not in required:
                n["status"] = "skipped"
        if calls:
            for c in calls:
                c["forced"] = True
    _brain_notes(runtime, tr)
    names = [c["tool"] + ("*" if c.get("forced") else "") for c in calls]
    tr.end(ev, "ok", ("Calling " + ", ".join(dict.fromkeys(names))) if calls else "No more tools needed", round=state.get("iteration", 0) + 1)
    return {"pending_calls": calls, "llm_transcript": transcript, "iteration": state.get("iteration", 0) + 1, "plan": needs, "trace": tr.events}


async def execute_tools_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    calls = state["pending_calls"]
    events = {}
    for c in calls:
        c.setdefault("id", uuid.uuid4().hex[:10])
        spec = REGISTRY.get(c["tool"])
        events[c["id"]] = tr.start("execute_tools", spec.title if spec else c["tool"], tool=c["tool"], call_id=c["id"])

    def on_exec_event(e: dict) -> None:  # retries and MCP→REST fallbacks, as they happen
        parent = events.get(e.get("call_id"))
        if parent:
            parent.setdefault("notes", []).append(e["summary"])
            tr.event({**{k: v for k, v in parent.items() if k != "started"}, "status": e["type"], "summary": e["summary"]})

    rt.executor.emit = on_exec_event
    runnable = [c for c in calls if REGISTRY.get(c["tool"]) is None or not REGISTRY[c["tool"]].write]
    blocked = [c for c in calls if c not in runnable]
    results = await rt.executor.call_many(runnable)
    out = []
    for c, r in zip(runnable, results):
        d = r.to_dict() | {"need": c.get("need"), "call_id": c["id"]}
        out.append(d)
        extra = {"transport": r.transport, "attempts": r.attempts}
        if r.fallback:
            extra["fallback"] = True
        tr.end(events[c["id"]], "ok" if r.ok else "error", r.summary, duration_ms=r.duration_ms, **extra)  # calls ran in parallel
    for c in blocked:  # a brain can only request read tools; writes need approval
        d = {"tool": c["tool"], "args": c["args"], "ok": False, "data": None, "need": c.get("need"), "call_id": c["id"], "transport": "none",
             "attempts": 0, "fallback": False, "duration_ms": 0, "summary": "Blocked: write actions need user approval",
             "error": {"kind": "forbidden", "message": "Write actions can only run after the user approves them", "status": None, "retryable": False}}
        out.append(d)
        tr.end(events[c["id"]], "error", d["summary"])

    transcript = state.get("llm_transcript")
    if transcript and transcript[-1]["role"] == "assistant":
        asked = [b["id"] for b in transcript[-1]["content"] if b.get("type") == "tool_use"]
        by_id = {d["call_id"]: d for d in out}
        blocks = [{"type": "tool_result", "tool_use_id": i, "content": compact_for_llm(by_id[i]), **({"is_error": True} if not by_id[i]["ok"] else {})}
                  for i in asked if i in by_id]
        if blocks:
            transcript = transcript + [{"role": "user", "content": blocks}]
    return {"results": (state.get("results") or []) + out, "pending_calls": [], "llm_transcript": transcript, "trace": tr.events}


def _analysis_summary(state: dict, out: dict) -> str:
    obs, route = out["observations"], out["route"]
    if route == "select":
        return "Need more: " + ", ".join(NEED_LABELS[n["need"]].lower() for n in out["plan"] if n["status"] == "pending")
    if route == "clarify":
        return "Ambiguous — " + out["clarify"]["question"]
    bits = []
    e = obs.get("eligibility")
    if e:
        if e["status"] == "eligible":
            bits.append(f"Eligible · {e['working_days']:g} working day(s) · {e['leave_type']['name']}")
        elif e["status"] == "holiday_only":
            bits.append("Dates are holidays/weekend — no leave needed")
        elif e["status"] == "not_eligible":
            bits.append(f"Not eligible — {e['reason']}")
        else:
            bits.append("Eligibility could not be verified")
        if e.get("team_checked"):
            bits.append(f"{len(e['conflicts'])} team conflict(s)" if e["conflicts"] else "no team conflict")
    if obs.get("matches") is not None:
        bits.append(f"{len(obs['matches']['matches'])} matching request(s)")
    if obs.get("failures"):
        bits.append(f"{len(obs['failures'])} tool failure(s) — will explain, not guess")
    if state["intent"]["type"] == "policy_question":
        bits.append(f"{len(obs.get('sources') or [])} policy section(s) found")
    if route == "action":
        bits.append("action ready for approval")
    return " · ".join(bits) or "Results complete"


async def analyze_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    tr = Trace(state)
    ev = tr.start("analyze", "Result analyzer")
    out = analyze_results(state, runtime.context.ctx, runtime.context.settings.max_tool_rounds)
    status = "warning" if out["observations"].get("failures") else "ok"
    tr.end(ev, status, _analysis_summary(state, out))
    return {**out, "trace": tr.events}


async def clarify_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    tr = Trace(state)
    c = state["clarify"]
    intent = state["intent"]
    question = c["question"]
    tr.note("clarify", "Clarification", question)
    msg = assistant_message(state, question, "clarification", suggestions=c.get("suggestions") or [], cards=cards_for(state), trace=tr.events)
    pending = {"intent": intent, "missing": c["missing"], "window": c.get("window") or intent.get("window"), "question": question}
    return {"messages": [msg], "pending_clarification": pending, "status": "awaiting_input", "trace": tr.events}


async def prepare_action_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    ev = tr.start("prepare_action", "Prepare action")
    action = prepare_action(state, rt.ctx)
    writer = get_stream_writer()
    text = await rt.brain.respond({**state, "pending_action": action}, rt.ctx, "confirm", on_token=lambda t: writer({"event": "token", "data": {"text": t}}))
    _brain_notes(runtime, tr)
    tr.end(ev, "ok", f"{action['title']}: " + ", ".join(f"{f['label']} {f['value']}" for f in action["fields"][:3]))
    tr.note("human_approval", "Human approval", "Waiting for your confirmation", status="waiting")
    sources = (state.get("observations") or {}).get("sources") or []
    msg = assistant_message(state, text, "approval_request", action=action, cards=cards_for(state),
                            citations=cited_sources(text, sources, state["intent"]["type"]), trace=list(tr.events))
    return {"pending_action": action, "messages": [msg], "status": "awaiting_approval", "trace": tr.events}


async def human_approval_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> Command:
    action = state["pending_action"]
    decision = interrupt({"type": "approval", "action": action})
    tr = Trace(state)
    if decision.get("superseded"):
        tr.note("human_approval", "Human approval", "Discarded — you moved on to something else", status="skipped")
        return Command(goto=END, update={"pending_action": {**action, "status": "discarded"}, "status": "completed", "trace": tr.events})
    approved = bool(decision.get("approved")) and decision.get("action_id") == action["id"]
    updated = {**action, "args": dict(action["args"])}
    comment = (decision.get("comment") or "").strip() or None
    if approved and action["type"] == "create_leave":
        choice = decision.get("leave_type")
        if choice and choice != updated["args"]["leave_type"]:
            if choice not in {o["code"] for o in action.get("options") or []}:
                approved, decision = False, {**decision, "error": "That leave type wasn't one of the checked options"}
            else:
                updated["args"]["leave_type"] = choice
        if comment:
            updated["args"]["reason"] = comment
        if decision.get("cc_emails") is not None:  # the list as edited on the card
            cc = list(dict.fromkeys(str(e).strip().lower() for e in decision["cc_emails"] if str(e).strip()))
            bad = [e for e in cc if not EMAIL.fullmatch(e)]
            if bad:
                approved, decision = False, {**decision, "error": f"Not valid email addresses: {', '.join(bad)}"}
            elif len(cc) > LEAVE_MAX_CC:
                approved, decision = False, {**decision, "error": f"You can copy up to {LEAVE_MAX_CC} people"}
            else:
                updated["args"]["cc_emails"] = cc
        if approved and not reason_ok(updated["args"].get("reason")):
            approved, decision = False, {**decision, "error": f"LeaveDesk needs a reason of at least {LEAVE_REASON_MIN_LENGTH} characters"}
    elif approved and action["type"] == "cancel_leave" and comment:
        updated["args"]["reason"] = comment
    elif approved and action["type"] == "decide_request":
        updated["args"]["comment"] = comment or updated["args"].get("comment")
        if action["requires_comment"] and not updated["args"]["comment"]:
            approved, decision = False, {**decision, "error": "A reason is required to reject a request"}
    if not approved:
        tr.note("human_approval", "Human approval", decision.get("error") or "Declined — nothing was changed", status="skipped")
        return Command(goto="respond", update={"decision": decision, "action_result": {"declined": True, "error": decision.get("error")},
                                               "pending_action": updated, "trace": tr.events})
    tr.note("human_approval", "Human approval", "Approved by you")
    return Command(goto="execute_action", update={"decision": decision, "pending_action": updated, "trace": tr.events})


async def execute_action_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    action = state["pending_action"]
    ev = tr.start("execute_action", "Execute", tool=action["tool"])
    previous = rt.claim_action(action["id"]) if rt.claim_action else None
    if previous is not None:  # the same approval arrived twice: never submit twice
        tr.end(ev, "ok", "Already executed — reusing the recorded result")
        return {"action_result": previous, "trace": tr.events}
    r = await rt.executor.call(action["tool"], action["args"], call_id=ev["id"])
    result = r.to_dict()
    if rt.save_action:
        rt.save_action(action["id"], result)
    tr.end(ev, "ok" if r.ok else "error", r.summary, transport=r.transport, attempts=r.attempts)
    return {"action_result": result, "trace": tr.events}


async def verify_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    """Read the result back from LeaveDesk instead of trusting the write call's response."""
    rt = runtime.context
    tr = Trace(state)
    action, res = state["pending_action"], state["action_result"]
    ev = tr.start("verify", "Verify", tool="get_leave_request")
    ver: dict = {"checked": False, "verified": False}
    if res.get("ok"):
        req = res["data"] if action["type"] != "decide_request" else res["data"]["request"]
        if action["type"] == "decide_request" and action["args"]["kind"] != "LEAVE":
            tr.end(ev, "skipped", "WFH requests are verified by the decision response")
            return {"verification": {"checked": True, "verified": True, "summary": "Decision recorded"}, "trace": tr.events}
        check = await rt.executor.call("get_leave_request", {"request_id": req["id"]}, call_id=ev["id"])
        if check.ok:
            d = check.data
            expected = {"create_leave": ("PENDING", "APPROVED"), "cancel_leave": ("CANCELLED",)}.get(action["type"])
            if action["type"] == "decide_request":
                outcome = res["data"]["outcome"]
                ok = d["status"] == outcome or (outcome == "ESCALATED" and d["approval_stage"] == "HR")
            else:
                ok = d["status"] in expected and (action["type"] != "create_leave" or (str(d["start_date"]) == action["args"]["start_date"]
                                                                                       and str(d["end_date"]) == action["args"]["end_date"]))
            ver = {"checked": True, "verified": ok, "status": d["status"],
                   "summary": f"Request #{d['id']} is {d['status'].lower()} in LeaveDesk" + ("" if ok else " — not what was expected")}
        else:
            ver = {"checked": False, "verified": False, "summary": check.summary}
    elif action["type"] == "create_leave" and (res.get("error") or {}).get("kind") == "unavailable":
        # The outcome is unknown (connection lost): look for the request instead of resubmitting it.
        check = await rt.executor.call("get_leave_requests", {"scope": "mine", "status": None, "start_date": action["args"]["start_date"],
                                                              "end_date": action["args"]["end_date"], "employee": None}, call_id=ev["id"])
        found = [r for r in (check.data or {}).get("requests", []) if check.ok and r["status"] in ("PENDING", "APPROVED")
                 and str(r["start_date"]) == action["args"]["start_date"] and str(r["end_date"]) == action["args"]["end_date"]]
        ver = {"checked": check.ok, "verified": bool(found), "found": bool(found),
               "summary": f"request #{found[0]['id']} exists and is {found[0]['status'].lower()}." if found else "No request was created."}
    else:
        tr.end(ev, "skipped", "Nothing to verify — the action did not run")
        return {"verification": ver, "trace": tr.events}
    tr.end(ev, "ok" if ver.get("verified") else "warning", ver.get("summary", ""))
    return {"verification": ver, "trace": tr.events}


async def respond_node(state: AgentState, runtime: Runtime[AgentRuntime]) -> dict:
    rt = runtime.context
    tr = Trace(state)
    mode = "result" if state.get("action_result") else "answer"
    ev = tr.start("respond", "Response")
    writer = get_stream_writer()
    text = await rt.brain.respond(state, rt.ctx, mode, on_token=lambda t: writer({"event": "token", "data": {"text": t}}))
    _brain_notes(runtime, tr)
    intent = state["intent"]
    sources = (state.get("observations") or {}).get("sources") or []
    citations = cited_sources(text, sources, intent["type"]) if mode == "answer" else []
    tr.end(ev, "ok", f"{len(text.split())} words" + (f" · {len(citations)} source(s)" if citations else ""))
    kind = "action_result" if mode == "result" else ("error" if (state.get("observations") or {}).get("failures") and not state.get("results") else "answer")
    outcome = None
    if mode == "result":
        res = state["action_result"]
        outcome = "declined" if res.get("declined") else ("done" if res.get("ok") or (state.get("verification") or {}).get("found") else "failed")
    msg = assistant_message(state, text, kind, cards=cards_for(state) if mode == "answer" else [], citations=citations,
                            suggestions=suggestions_for(intent, rt.ctx) if mode == "answer" else [], trace=tr.events,
                            action=state.get("pending_action") if mode == "result" else None, outcome=outcome)
    slots = {"intent": {k: v for k, v in intent.items() if k not in ("needs", "clarification", "query")}}
    return {"messages": [msg], "slots": slots, "status": "completed", "trace": tr.events}


# ---- graph ----------------------------------------------------------------------

def _after_planner(state: AgentState) -> str:
    return state["route"]


def _after_select(state: AgentState) -> str:
    return "execute_tools" if state.get("pending_calls") else "analyze"


def _after_analyze(state: AgentState) -> str:
    return {"select": "select", "clarify": "clarify", "action": "prepare_action"}.get(state["route"], "respond")


def build_graph() -> StateGraph:
    g = StateGraph(AgentState, context_schema=AgentRuntime)
    g.add_node("context", context_node)
    g.add_node("intent", intent_node)
    g.add_node("planner", planner_node)
    g.add_node("select", select_node)
    g.add_node("execute_tools", execute_tools_node)
    g.add_node("analyze", analyze_node)
    g.add_node("clarify", clarify_node)
    g.add_node("prepare_action", prepare_action_node)
    g.add_node("human_approval", human_approval_node, destinations=("execute_action", "respond", END))
    g.add_node("execute_action", execute_action_node)
    g.add_node("verify", verify_node)
    g.add_node("respond", respond_node)

    g.add_edge(START, "context")
    g.add_edge("context", "intent")
    g.add_edge("intent", "planner")
    g.add_conditional_edges("planner", _after_planner, {"clarify": "clarify", "respond": "respond", "select": "select"})
    g.add_conditional_edges("select", _after_select, {"execute_tools": "execute_tools", "analyze": "analyze"})
    g.add_edge("execute_tools", "analyze")
    g.add_conditional_edges("analyze", _after_analyze, {"select": "select", "clarify": "clarify", "prepare_action": "prepare_action", "respond": "respond"})
    g.add_edge("prepare_action", "human_approval")
    g.add_edge("execute_action", "verify")
    g.add_edge("verify", "respond")
    g.add_edge("clarify", END)
    g.add_edge("respond", END)
    return g
