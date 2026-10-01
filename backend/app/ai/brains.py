"""The agent's "brains": what understands the request, picks tools and words the answer.

- RuleBrain: deterministic and offline. Used by the evaluation suite, and as the fallback when
  Claude is unavailable.
- ClaudeBrain: Claude via the Anthropic SDK - structured intent extraction, tool selection with
  strict tool schemas, and a grounded, streamed answer.

Everything safety-relevant is outside the brain: identity comes from AgentContext, required steps
are forced by the planner, write actions only run after human approval, and LeaveDesk's API
decides what is allowed.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from typing import Callable, Literal, Optional

from pydantic import BaseModel, Field

from . import nlu
from .config import AISettings, get_ai_settings
from .context import AgentContext
from .dates import describe_range, week_start
from .planning import INTERNAL_NEEDS, NEED_TOOLS, TOOL_NEEDS, rule_calls
from .respond import citations_text, compose, confirm_text, result_text
from .tools import compact_for_llm, read_tools

logger = logging.getLogger(__name__)
TokenFn = Callable[[str], None]


class RuleBrain:
    name = "rules"

    async def analyze(self, text: str, ctx: AgentContext, memory: dict) -> dict:
        return nlu.analyze(text, ctx, memory)

    async def select_tools(self, state: dict, ctx: AgentContext) -> tuple[list[dict], list | None]:
        return rule_calls(state, ctx), None

    async def respond(self, state: dict, ctx: AgentContext, mode: str, on_token: TokenFn | None = None) -> str:
        if mode == "confirm":
            return confirm_text(state, ctx)
        if mode == "result":
            return result_text(state, ctx)
        return compose(state, ctx)


# ---- Claude ---------------------------------------------------------------------

Need = Literal[tuple(n for n in NEED_TOOLS if n not in INTERNAL_NEEDS)]  # type: ignore[valid-type]


class IntentOut(BaseModel):
    intent: Literal[nlu.INTENTS]  # type: ignore[valid-type]
    leave_type: Optional[str] = Field(description="Leave type as the user said it (casual, sick, annual, unpaid, reserve...), else null")
    start_date: Optional[str] = Field(description="YYYY-MM-DD, only when the user gave specific dates")
    end_date: Optional[str] = Field(description="YYYY-MM-DD; same as start_date for a single day")
    dates_vague: bool = Field(description="True when a leave request names only a vague period such as 'next week'")
    window_start: Optional[str] = Field(description="YYYY-MM-DD start of a vague period or of the period asked about (holidays, team calendar)")
    window_end: Optional[str] = Field(description="YYYY-MM-DD end of that period")
    window_label: Optional[str] = Field(description="How the user named the period, e.g. 'next week'")
    half_day_session: Optional[Literal["FIRST_HALF", "SECOND_HALF"]] = Field(description="Set only for half-day leave")
    request_id: Optional[int] = Field(description="Leave request number, if given")
    employee: Optional[str] = Field(description="Another person's name when asking about someone else; null for the user")
    query: Optional[str] = Field(description="For policy questions: the question in plain words; for lookups: the search text")
    reason: Optional[str] = Field(description="Reason for the leave or for a rejection, copied exactly as the user wrote it, if given")
    cc: list[str] = Field(description="People or email addresses the user wants copied (CC) on a leave application, as written; empty if none")
    status: Optional[Literal["PENDING", "APPROVED", "REJECTED", "CANCELLED"]] = Field(description="Status filter, if any")
    year: Optional[int] = Field(description="Year asked about, if not implied by dates")
    scope: Optional[Literal["team", "department", "company"]] = Field(description="For team calendar questions")
    followup: bool = Field(description="True when this continues or answers the previous turn")
    information_needed: list[Need] = Field(description="Only the information this request needs")  # type: ignore[valid-type]
    clarification_question: Optional[str] = Field(description="Only if essential information is missing and cannot be inferred")


INTENT_SYSTEM = """You read one message sent to the LeaveDesk HR assistant and extract what the employee wants, as structured data. You never answer the message.

Intents:
- leave_balance: how much leave they (or a named colleague) have
- holidays: public or optional holidays in a period
- leave_eligibility: whether they could take particular dates - a question; nothing is submitted
- apply_leave: they want leave submitted ("apply", "book", "I want to take ...")
- cancel_leave: cancel one of their leave requests
- leave_history, leave_requests: past leave, or the status of their requests
- policy_question: rules and entitlements (carry forward, notice, maternity, paternity, WFH, how approvals work, whether something is allowed)
- team_calendar: who is away, clashes with teammates
- pending_approvals, approve_request, reject_request: a manager's or HR's approval work
- employee_lookup, profile, leave_report, org_overview, help, unknown

Dates: resolve to ISO dates (YYYY-MM-DD) using <today>. Leave planning is in the future unless the user clearly means the past. When a leave request names only a vague period ("next week", "sometime in November"), set dates_vague to true, put that period in window_start / window_end / window_label and leave start_date / end_date null - the assistant will ask which days. For holiday and team-calendar questions, put the period asked about in window_start / window_end.

Memory: use <memory>. A reply to an open question completes that earlier request (for example "Monday to Wednesday" after "Which dates next week?" means those days of that week). A follow-up such as "what about the 20th instead?" keeps the previous intent and leave type and replaces the dates.

People: LeaveDesk has already identified the user. Never fill in their own name or ID; set employee only when they ask about someone else.

Leave applications: LeaveDesk requires a written reason. Put the user's reason in reason exactly as they wrote it, and never invent one - the assistant asks when it is missing. Put anyone they want copied ("cc Priya", "keep neha@... in CC") in cc, names or addresses as written.

information_needed: choose only what this request needs. A balance question needs only leave_balance; a holiday question only holidays; checking or applying for dates usually needs leave_balance, holidays, leave_policy, team_calendar and leave_calculation."""

TOOLS_SYSTEM = """You are the tool-selection step of LeaveDesk's HR assistant. Gather the facts needed to answer the employee's request by calling LeaveDesk tools. LeaveDesk is the source of truth: never assume a balance, holiday, rule or date that a tool can tell you.

- You act for the signed-in employee in <context>. LeaveDesk identifies them, so leave `employee` null for them; set it only for someone else named in the request.
- Call only the tools this request needs, and call independent tools together in one turn.
- Use the ISO dates given in <request>.
- calculate_leave_days is a dry run with LeaveDesk's own rules (working days, holidays, balance, notice, maximum consecutive days, overlaps). Use it to check dates. When no leave type was named, check the plausible paid types from get_leave_types.
- You cannot submit, cancel, approve or reject anything. Those actions happen in a separate step after the user confirms.
- If a tool fails or LeaveDesk denies access, do not retry it with invented arguments; the failure will be explained to the user.
- When you have enough information, reply with the single word: done"""

RESPOND_SYSTEM = """You are LeaveDesk Assistant, the HR assistant inside the LeaveDesk leave management app. Write the reply to the employee.

Grounding rules:
- Use only facts in <facts>: results from LeaveDesk tools, the system's observations, and retrieved HR policy sections. Do not add rules, numbers, dates or names that are not there.
- Policy statements must come from <policy_sources>. Cite them inline as [1], [2] using the source id. If no source covers the question, say you couldn't find it in the HR policies and suggest asking HR.
- If a tool failed or access was denied (errors in <facts>), say plainly what couldn't be verified. Never estimate a missing number.
- LeaveDesk's eligibility check (observations.eligibility) is authoritative for whether dates are allowed and how many working days they cost.

Style: friendly and concise; lead with the answer. Use short bullet lists for breakdowns (requested days, holidays, working days, balance before and after). Use **bold** for the key numbers. No headings. Don't mention tools, JSON or internal steps. Write dates like "Mon 05 Oct"."""

MODES = {
    "answer": "Answer the request.",
    "confirm": ("The system has prepared the action in <action>. The user will see a confirmation card with buttons, so do not claim it has been "
                "submitted. Summarize what was checked (working days, holidays, balance before and after, team clashes, the relevant policy) "
                "and end by asking whether to go ahead."),
}


def _extra(s: AISettings) -> dict:
    if not s.llm_fallbacks:
        return {}
    return {"extra_headers": {"anthropic-beta": "server-side-fallback-2026-07-01"}, "extra_body": {"fallbacks": "default"}}


def echo_blocks(content: list) -> list[dict]:
    """Assistant content to send back next turn. After a mid-output fallback, blocks before the last
    `fallback` marker other than text are dropped, as the API requires."""
    blocks = [b.model_dump(mode="json", exclude_none=True) if hasattr(b, "model_dump") else dict(b) for b in content]
    last_fb = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    out = []
    for i, b in enumerate(blocks):
        if b.get("type") == "fallback":
            continue
        if i < last_fb and b.get("type") != "text":
            continue
        if b.get("type") not in ("text", "thinking", "redacted_thinking", "tool_use"):
            continue
        out.append(b)
    return out


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _memory_block(memory: dict, ctx: AgentContext) -> str:
    parts = []
    last = (memory.get("slots") or {}).get("intent")
    if last:
        keep = {k: last.get(k) for k in ("type", "leave_type", "start_date", "end_date", "window", "employee") if last.get(k)}
        parts.append(f"previous request: {json.dumps(keep)}")
    pending = memory.get("pending_clarification")
    if pending:
        parts.append(f"open question the assistant asked: {pending.get('question')!r}; about: {json.dumps({k: pending['intent'].get(k) for k in ('type', 'leave_type', 'window')})}")
    hist = memory.get("history") or []
    if hist:
        parts.append("recent conversation:\n" + "\n".join(f"{m['role']}: {m['content'][:400]}" for m in hist))
    return "\n".join(parts) or "none"


class ClaudeBrain:
    name = "claude"

    def __init__(self, settings: AISettings | None = None):
        import anthropic

        self._anthropic = anthropic
        self.s = settings or get_ai_settings()
        kwargs = {"api_key": self.s.anthropic_api_key} if self.s.anthropic_api_key else {}
        self.client = anthropic.AsyncAnthropic(timeout=self.s.llm_timeout_seconds, max_retries=2, **kwargs)
        self.rules = RuleBrain()
        self.notes: list[str] = []  # fallbacks taken this turn, surfaced in the trace

    def _degraded(self, step: str, exc: Exception) -> None:
        logger.warning("Claude %s failed (%s); using the rule-based brain", step, exc)
        self.notes.append(f"Claude unavailable for {step} ({exc.__class__.__name__}); used the rule-based fallback")

    # -- intent -----------------------------------------------------------------

    async def analyze(self, text: str, ctx: AgentContext, memory: dict) -> dict:
        baseline = nlu.analyze(text, ctx, memory)
        if baseline.get("answered") == "reason":
            return baseline  # the answer to "what's the reason?" is stored in the user's own words, not a model's paraphrase
        nxt = week_start(ctx.today) + timedelta(days=7)
        prompt = (
            f"<today>{ctx.today.strftime('%A')} {ctx.today.isoformat()}; next week is {describe_range(nxt, nxt + timedelta(days=6))}</today>\n"
            f"<employee>{json.dumps({'name': ctx.name, 'role': ctx.role_label, 'country': ctx.country, 'department': ctx.department})}</employee>\n"
            f"<memory>\n{_memory_block(memory, ctx)}\n</memory>\n<message>{text}</message>"
        )
        try:
            resp = await self.client.messages.parse(
                model=self.s.model, max_tokens=8000, system=INTENT_SYSTEM, messages=[{"role": "user", "content": prompt}],
                output_format=IntentOut, output_config={"effort": self.s.effort_intent}, **_extra(self.s),
            )
        except self._anthropic.APIError as exc:
            self._degraded("intent analysis", exc)
            return baseline
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            self.notes.append("Claude declined intent analysis; used the rule-based analysis")
            return baseline
        o: IntentOut = resp.parsed_output
        intent = dict(baseline)
        intent.update(
            type=o.intent, leave_type=o.leave_type, start_date=_iso(o.start_date), end_date=_iso(o.end_date) or _iso(o.start_date),
            half_day_session=o.half_day_session, duration="HALF_DAY" if o.half_day_session else "FULL_DAY", request_id=o.request_id,
            employee=o.employee, query=o.query or text, reason=o.reason, status=o.status, year=o.year, scope=o.scope, followup=o.followup,
            needs=list(dict.fromkeys(o.information_needed)), source="claude", clarification=o.clarification_question,
            cc=[c.strip() for c in o.cc if c.strip()] or baseline.get("cc") or [],
        )
        ws, we = _iso(o.window_start), _iso(o.window_end)
        intent["window"] = {"start": ws, "end": we, "kind": "window", "label": o.window_label} if ws and we else None
        if o.dates_vague:
            intent["start_date"] = intent["end_date"] = None
        # The model's dates are checked against the deterministic parser: keep the parser's when the model gave none.
        if not intent["start_date"] and not o.dates_vague and baseline.get("start_date"):
            intent["start_date"], intent["end_date"] = baseline["start_date"], baseline["end_date"]
        if intent["employee"] and intent["employee"].split()[0].lower() == ctx.first_name.lower():
            intent["employee"] = None
        if intent["start_date"] and intent["end_date"] and intent["end_date"] < intent["start_date"]:
            intent["end_date"] = intent["start_date"]
        return intent

    # -- tools ------------------------------------------------------------------

    async def select_tools(self, state: dict, ctx: AgentContext) -> tuple[list[dict], list | None]:
        transcript = list(state.get("llm_transcript") or [])
        if not transcript:
            intent = {k: v for k, v in state["intent"].items() if v not in (None, [], "", False) and k not in ("source", "clarification")}
            pending = [n for n in state["plan"] if n["status"] == "pending"]
            plan = ", ".join(f"{n['need']} ({NEED_TOOLS[n['need']]})" for n in pending) or "none"
            transcript = [{"role": "user", "content": (
                f"<context>{json.dumps(ctx.public())}</context>\n<request>{json.dumps(intent)}</request>\n"
                f"<plan>Suggested information: {plan}</plan>")}]
        elif transcript[-1]["role"] == "assistant":
            return [], transcript
        try:
            resp = await self.client.messages.create(
                model=self.s.model, max_tokens=16000, system=TOOLS_SYSTEM, messages=transcript, tool_choice={"type": "auto"},
                tools=[t.claude_tool() for t in read_tools()], output_config={"effort": self.s.effort_tools}, **_extra(self.s),
            )
        except self._anthropic.APIError as exc:
            self._degraded("tool selection", exc)
            return rule_calls(state, ctx), None
        if resp.stop_reason in ("refusal", "max_tokens"):
            self.notes.append(f"Claude stopped tool selection ({resp.stop_reason}); continuing with required steps only")
            return [], transcript
        content = echo_blocks(resp.content)
        transcript.append({"role": "assistant", "content": content})
        calls = [{"id": b["id"], "tool": b["name"], "args": b["input"], "need": TOOL_NEEDS.get(b["name"])} for b in content if b["type"] == "tool_use"]
        return calls, transcript

    # -- answer -----------------------------------------------------------------

    async def respond(self, state: dict, ctx: AgentContext, mode: str, on_token: TokenFn | None = None) -> str:
        if mode == "result":
            return result_text(state, ctx)  # outcomes of write actions are reported verbatim from LeaveDesk
        facts = {"observations": {k: v for k, v in (state.get("observations") or {}).items() if k not in ("sources",)},
                 "tool_results": [{"tool": r["tool"], "result": json.loads(compact_for_llm(r))} for r in state.get("results") or []]}
        sources = (state.get("observations") or {}).get("sources") or []
        src = "\n".join(f"[{i + 1}] {s['doc_title']} §{s['section'] or s['heading']} {s['heading']}: {s['snippet']}" for i, s in enumerate(sources)) or "none"
        hist = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in (state.get("messages") or [])[-5:-1])
        prompt = (
            f"<context>{json.dumps(ctx.public())}</context>\n<conversation>{hist or 'none'}</conversation>\n"
            f"<message>{state['user_message']}</message>\n<request>{json.dumps(state['intent'])}</request>\n"
            f"<facts>{json.dumps(facts, default=str)}</facts>\n<policy_sources>\n{src}\n</policy_sources>\n"
            + (f"<action>{json.dumps(state['pending_action'])}</action>\n" if mode == "confirm" else "")
            + f"<task>{MODES.get(mode, MODES['answer'])}</task>"
        )
        try:
            async with self.client.messages.stream(
                model=self.s.model, max_tokens=16000, system=RESPOND_SYSTEM, messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self.s.effort_response}, **_extra(self.s),
            ) as stream:
                async for text in stream.text_stream:
                    if on_token:
                        on_token(text)
                final = await stream.get_final_message()
        except self._anthropic.APIError as exc:
            self._degraded("the answer", exc)
            return await self.rules.respond(state, ctx, mode)
        if final.stop_reason == "refusal":
            self.notes.append("Claude declined to write the answer; used the rule-based answer")
            return await self.rules.respond(state, ctx, mode)
        blocks = echo_blocks(final.content)
        return "".join(b["text"] for b in blocks if b["type"] == "text").strip()


def cited_sources(text: str, sources: list[dict], intent_type: str) -> list[dict]:
    """The policy sections an answer relies on: those cited as [n], else the top ones for policy answers."""
    ids = {int(n) for n in re.findall(r"\[(\d+)\]", text)}
    cited = [s for i, s in enumerate(sources) if i + 1 in ids]
    if cited:
        return cited
    if not sources:
        return []
    if intent_type == "policy_question":
        return sources[:2]
    return [s for s in sources[:1] if citations_text([s]) in text or s["doc_title"] in text]


def get_brain(kind: str | None = None):
    s = get_ai_settings()
    kind = kind or s.brain
    if kind == "auto":
        import os

        kind = "claude" if (s.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")) else "rules"
    if kind == "claude":
        try:
            return ClaudeBrain(s)
        except Exception as exc:  # e.g. the SDK cannot resolve credentials
            logger.warning("Claude brain unavailable (%s); using rules", exc)
    return RuleBrain()
