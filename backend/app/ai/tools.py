"""LeaveDesk tools for the agent, defined once and exposed three ways:

- to Claude as tool definitions (read-only tools only - writes run after human approval),
- as MCP tools by the LeaveDesk MCP server (`mcp_server.py`),
- directly, by `ToolExecutor`.

Every tool is a thin wrapper around an existing LeaveDesk REST endpoint called with the user's own
credentials, so validation, business rules and authorization stay in the backend. Arguments name
people and leave types in plain words ("Rohan", "casual"); the tool resolves them through the API.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable

import jsonschema

from ..schemas import LEAVE_MAX_CC, LEAVE_REASON_MIN_LENGTH
from .config import get_ai_settings
from .gateway import GatewayError, LeaveDeskGateway

logger = logging.getLogger(__name__)

SELF_WORDS = {"me", "myself", "i", "self", "my", "mine"}
LEAVE_TYPE_WORDS = {
    "casual": ("casual",),
    "sick": ("sick", "medical", "ill"),
    "annual": ("annual", "earned", "privilege", "vacation", "pto", "planned"),
    "unpaid": ("unpaid", "lwp", "without pay"),
    "reserve": ("reserve", "miluim"),
}


class ToolFailure(Exception):
    """A tool could not produce a result. kind: forbidden | not_found | ambiguous | invalid | unavailable | error."""

    def __init__(self, message: str, kind: str = "error", status: int | None = None, retryable: bool = False, options: list | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.options = options or []

    def to_dict(self) -> dict:
        return {"kind": self.kind, "message": str(self), "status": self.status, "retryable": self.retryable, "options": self.options}

    @classmethod
    def from_gateway(cls, exc: GatewayError) -> "ToolFailure":
        if exc.status == 403:
            return cls(f"Access denied by LeaveDesk: {exc}", "forbidden", 403)
        if exc.status == 404:
            return cls(str(exc), "not_found", 404)
        if exc.status and 400 <= exc.status < 500:
            return cls(str(exc), "invalid", exc.status)
        return cls(str(exc), "unavailable", exc.status, retryable=exc.retryable)


@dataclass
class ToolEnv:
    gateway: LeaveDeskGateway


@dataclass
class ToolSpec:
    name: str
    mcp_name: str
    title: str
    description: str
    properties: dict
    run: Callable[[ToolEnv, dict], Awaitable[Any]]
    summarize: Callable[[Any, dict], str]
    compact: Callable[[Any], Any] = lambda d: d
    write: bool = False
    audience: str = "all"  # all | approver | hr - informational; the backend enforces access

    @property
    def schema(self) -> dict:
        """Strict schema for Claude: every property present, optional ones nullable."""
        return {"type": "object", "properties": self.properties, "required": list(self.properties), "additionalProperties": False}

    @property
    def mcp_schema(self) -> dict:
        """MCP clients may omit optional arguments, so only non-nullable ones are required."""
        required = [k for k, v in self.properties.items() if "anyOf" not in v]
        return {"type": "object", "properties": self.properties, "required": required, "additionalProperties": False}

    def claude_tool(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema, "strict": True}


def _opt(kind: str, description: str, enum: list | None = None) -> dict:
    inner: dict = {"type": kind}
    if enum:
        inner["enum"] = enum
    if kind == "string" and description.lower().startswith("iso date"):
        inner["format"] = "date"
    return {"anyOf": [inner, {"type": "null"}], "description": description}


def _req(kind: str, description: str, enum: list | None = None) -> dict:
    d: dict = {"type": kind, "description": description}
    if enum:
        d["enum"] = enum
    return d


def _date(value: str | None, field_name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ToolFailure(f"{field_name} must be an ISO date (YYYY-MM-DD)", "invalid") from exc


async def _call(coro):
    try:
        return await coro
    except GatewayError as exc:
        raise ToolFailure.from_gateway(exc) from exc


def _brief(e: dict | None) -> dict | None:
    if not e:
        return None
    return {k: e.get(k) for k in ("id", "full_name", "designation", "department", "country_code")}


# ---- resolution helpers --------------------------------------------------------

async def resolve_employee(env: ToolEnv, employee: str | None) -> dict | None:
    """None means "the signed-in user". Otherwise the directory entry for the named person."""
    if employee is None or not str(employee).strip() or str(employee).strip().lower() in SELF_WORDS:
        return None
    me = await _call(env.gateway.me())
    name = str(employee).strip()
    if name.lower() in {me["full_name"].lower(), me["first_name"].lower(), me["email"].lower(), me["employee_code"].lower()}:
        return None
    rows = await _call(env.gateway.cached_get("/employees", q=name))
    exact = [r for r in rows if name.lower() in (r["full_name"].lower(), r["employee_code"].lower(), r["email"].lower())]
    if len(exact) == 1:
        return exact[0]
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise ToolFailure(f"No one named '{name}' was found in the directory", "not_found")
    raise ToolFailure(f"'{name}' matches {len(rows)} people", "ambiguous", options=[r["full_name"] for r in rows[:6]])


async def leave_types_for_me(env: ToolEnv) -> list[dict]:
    me = await _call(env.gateway.me())
    return await _call(env.gateway.cached_get("/leave-types", employee_id=me["id"]))


def match_leave_type(types: list[dict], wanted: str) -> dict:
    w = wanted.strip().lower()
    for t in types:
        if w in (t["code"].lower(), t["name"].lower(), str(t["id"])):
            return t
    keys = [k for k, words in LEAVE_TYPE_WORDS.items() if any(word in w for word in words)] or [w]
    found = [t for t in types if any(k in t["name"].lower() or k in t["code"].lower() for k in keys)]
    if len(found) == 1:
        return found[0]
    names = [f"{t['name']} ({t['code']})" for t in types]
    if not found:
        raise ToolFailure(f"'{wanted}' is not one of your leave types: {', '.join(names)}", "invalid", options=names)
    raise ToolFailure(f"'{wanted}' matches several leave types", "ambiguous", options=[f"{t['name']} ({t['code']})" for t in found])


async def resolve_leave_type(env: ToolEnv, wanted: str) -> dict:
    return match_leave_type(await leave_types_for_me(env), wanted)


def _country_of(me: dict) -> str | None:
    return me.get("country_code") or (me.get("holiday_calendar") or {}).get("country_code")


# ---- read tools -----------------------------------------------------------------

async def _profile(env: ToolEnv, a: dict) -> dict:
    target = await resolve_employee(env, a.get("employee"))
    if target is None:
        me = await _call(env.gateway.me())
        return {k: v for k, v in me.items() if k != "settings"}
    return await _call(env.gateway.get(f"/employees/{target['id']}"))


def _profile_compact(d: dict) -> dict:
    keys = ("id", "employee_code", "full_name", "designation", "department", "country_code", "location", "role",
            "employment_type", "joining_date", "is_manager", "is_hr", "direct_report_count")
    out = {k: d.get(k) for k in keys if k in d}
    out["manager"] = (d.get("manager") or {}).get("full_name")
    out["holiday_calendar"] = (d.get("holiday_calendar") or {}).get("name")
    return out


async def _balance(env: ToolEnv, a: dict) -> dict:
    year = a.get("year") or date.today().year
    target = await resolve_employee(env, a.get("employee"))
    if target is None:
        rows = await _call(env.gateway.get("/leaves/my/balances", year=year))
    else:
        rows = await _call(env.gateway.get(f"/employees/{target['id']}/balances", year=year))
    rows = [r for r in rows if r["applicable"] or r["used"] or r["pending"]]
    if a.get("leave_type"):
        types = [{"id": r["leave_type_id"], "code": r["leave_type_code"], "name": r["leave_type_name"]} for r in rows]
        wanted = match_leave_type(types, a["leave_type"])
        rows = [r for r in rows if r["leave_type_id"] == wanted["id"]]
    return {"year": year, "employee": _brief(target) if target else "me", "balances": rows}


def _balance_compact(d: dict) -> dict:
    keys = ("leave_type_code", "leave_type_name", "is_unlimited", "is_paid", "annual_quota", "carried_forward", "credited", "used", "pending", "available")
    return {"year": d["year"], "employee": d["employee"], "balances": [{k: r[k] for k in keys} for r in d["balances"]]}


def _balance_summary(d: dict, a: dict) -> str:
    parts = []
    for r in d["balances"]:
        if r["is_unlimited"]:
            continue
        parts.append(f"{r['leave_type_name']} {r['available']:g}")
    who = "" if d["employee"] == "me" else f"{d['employee']['full_name']}: "
    return who + (", ".join(parts) + " days available" if parts else "No quota-based leave types")


async def _leave_types(env: ToolEnv, a: dict) -> dict:
    me = await _call(env.gateway.me())
    return {"country": _country_of(me), "leave_types": await leave_types_for_me(env)}


def _leave_types_compact(d: dict) -> dict:
    keys = ("code", "name", "is_paid", "is_unlimited", "annual_quota", "accrual_frequency", "carry_forward_enabled",
            "max_carry_forward", "allow_half_day", "allow_backdated", "min_notice_days", "max_consecutive_days")
    return {"country": d["country"], "leave_types": [{k: t[k] for k in keys} for t in d["leave_types"]]}


async def _holidays(env: ToolEnv, a: dict) -> dict:
    start, end = _date(a.get("start_date"), "start_date"), _date(a.get("end_date"), "end_date")
    year = a.get("year")
    if start is None and end is None:
        y = year or date.today().year
        start, end = date(y, 1, 1), date(y, 12, 31)
    start = start or end
    end = end or start
    if end < start:
        raise ToolFailure("end_date is before start_date", "invalid")
    rows: list[dict] = []
    for y in range(start.year, end.year + 1):
        rows += await _call(env.gateway.get("/holidays", year=y))
    rows = [h for h in rows if start.isoformat() <= str(h["date"]) <= end.isoformat()]
    me = await _call(env.gateway.me())
    return {"start": start.isoformat(), "end": end.isoformat(), "calendar": (me.get("holiday_calendar") or {}).get("name"),
            "country": _country_of(me), "weekend_days": me["settings"]["weekend_days"], "holidays": rows}


def _holidays_compact(d: dict) -> dict:
    keys = ("date", "weekday", "name", "is_optional", "opted_in")
    return {**{k: d[k] for k in ("start", "end", "calendar", "country", "weekend_days")},
            "holidays": [{k: h.get(k) for k in keys} for h in d["holidays"]]}


def _holidays_summary(d: dict, a: dict) -> str:
    hs = d["holidays"]
    if not hs:
        return f"No holidays in {d['calendar'] or 'your'} calendar for this period"
    names = ", ".join(h["name"] for h in hs[:3]) + ("…" if len(hs) > 3 else "")
    return f"{len(hs)} holiday{'s' if len(hs) != 1 else ''} ({names})"


async def _team_calendar(env: ToolEnv, a: dict) -> dict:
    start, end = _date(a["start_date"], "start_date"), _date(a["end_date"], "end_date")
    if end < start:
        raise ToolFailure("end_date is before start_date", "invalid")
    data = await _call(env.gateway.get("/calendar", start=start.isoformat(), end=end.isoformat(), scope=a.get("scope") or "team", include_pending="true"))
    me = await _call(env.gateway.me())
    data["me_id"] = me["id"]
    return data


def _team_calendar_compact(d: dict) -> dict:
    def leave(r):
        return {"employee": r["employee"]["full_name"], "is_me": r["employee"]["id"] == d["me_id"], "leave_type": r["leave_type"]["name"],
                "start": str(r["start_date"]), "end": str(r["end_date"]), "status": r["status"], "days": r["total_days"]}
    return {
        "start": str(d["start"]), "end": str(d["end"]), "members": d["members"],
        "leaves": [leave(r) for r in d["leaves"]],
        "wfh": [{"employee": w["employee"]["full_name"], "start": str(w["start_date"]), "end": str(w["end_date"]), "status": w["status"]} for w in d["wfh"]],
        "holidays": [{"date": str(h["date"]), "name": h["name"], "country": h.get("country_code")} for h in d["holidays"]],
    }


def _team_calendar_summary(d: dict, a: dict) -> str:
    others = {r["employee"]["full_name"] for r in d["leaves"] if r["employee"]["id"] != d["me_id"]}
    if not others:
        return f"No teammates away ({d['members']} people in view)"
    return f"{len(others)} teammate{'s' if len(others) != 1 else ''} away: " + ", ".join(sorted(others)[:3]) + ("…" if len(others) > 3 else "")


async def _calculate(env: ToolEnv, a: dict) -> dict:
    lt = await resolve_leave_type(env, a["leave_type"])
    start, end = _date(a["start_date"], "start_date"), _date(a["end_date"], "end_date")
    duration = a.get("duration") or "FULL_DAY"
    body = {"leave_type_id": lt["id"], "start_date": start.isoformat(), "end_date": end.isoformat(), "duration_type": duration}
    if duration == "HALF_DAY":
        body["half_day_session"] = a.get("half_day_session") or "FIRST_HALF"
    base = {"leave_type": {k: lt[k] for k in ("id", "code", "name", "is_unlimited", "max_consecutive_days", "min_notice_days", "allow_half_day")},
            "start_date": start.isoformat(), "end_date": end.isoformat(), "duration": duration,
            "calendar_days": (end - start).days + 1}
    try:
        preview = await env.gateway.post("/leaves/preview", body, exclude_id=a.get("exclude_request_id"))
    except GatewayError as exc:
        if exc.status == 400:  # a business rule said no: that is the answer, not a tool failure
            return {**base, "eligible": False, "reason": str(exc)}
        raise ToolFailure.from_gateway(exc) from exc
    return {**base, "eligible": True, "reason": None, **preview}


def _calculate_summary(d: dict, a: dict) -> str:
    if not d["eligible"]:
        return f"{d['leave_type']['name']}: not allowed - {d['reason']}"
    hol = [n for n in d["non_working"] if n["reason"] != "Weekend"]
    s = f"{d['leave_type']['name']}: {d['total_days']:g} working day{'s' if d['total_days'] != 1 else ''}"
    if hol:
        s += f", {len(hol)} holiday{'s' if len(hol) != 1 else ''} excluded"
    if d.get("balance_after") is not None:
        s += f", {d['balance_after']:g} left after"
    return s


async def _policy(env: ToolEnv, a: dict) -> dict:
    from .rag import get_retriever

    me = await _call(env.gateway.me())
    country = _country_of(me)
    codes = []
    if a.get("leave_type"):
        try:
            codes = [(await resolve_leave_type(env, a["leave_type"]))["code"]]
        except ToolFailure:
            codes = []
    hits = await asyncio.to_thread(get_retriever().search, a["query"], country, codes, 4)
    return {"query": a["query"], "country": country, "sources": [h.citation() for h in hits]}


def _policy_compact(d: dict) -> dict:
    return {"query": d["query"], "country": d["country"],
            "sources": [{"id": i + 1, "document": s["doc_title"], "section": s["section"], "heading": s["heading"], "text": s["snippet"]}
                        for i, s in enumerate(d["sources"])]}


def _policy_summary(d: dict, a: dict) -> str:
    if not d["sources"]:
        return "No matching policy section found"
    s = d["sources"][0]
    more = f" (+{len(d['sources']) - 1} more)" if len(d["sources"]) > 1 else ""
    return f"{s['doc_title']} §{s['section'] or s['heading']}{more}"


def _request_compact(r: dict) -> dict:
    out = {"id": r["id"], "kind": r.get("kind", "LEAVE"), "employee": r["employee"]["full_name"], "start": str(r["start_date"]), "end": str(r["end_date"]),
           "days": r["total_days"], "status": r["status"], "reason": r.get("reason")}
    if r.get("cc_emails"):
        out["cc"] = r["cc_emails"]
    if r.get("leave_type"):
        out["leave_type"] = r["leave_type"]["name"]
        out["leave_type_code"] = r["leave_type"]["code"]
    if r.get("duration_type") == "HALF_DAY":
        out["half_day"] = r.get("half_day_session")
    if r.get("current_approver"):
        out["awaiting"] = r["current_approver"]["full_name"]
    for k in ("approval_stage", "awaiting_me", "can_override"):
        if k in r:
            out[k] = r[k]
    return out


async def _history(env: ToolEnv, a: dict) -> dict:
    target = await resolve_employee(env, a.get("employee"))
    if target is None:
        rows = await _call(env.gateway.get("/leaves/my", year=a.get("year"), status=a.get("status")))
    else:
        rows = await _call(env.gateway.get(f"/employees/{target['id']}/leaves", year=a.get("year")))
        if a.get("status"):
            rows = [r for r in rows if r["status"] == a["status"]]
    return {"employee": _brief(target) if target else "me", "year": a.get("year"), "requests": rows}


def _requests_compact(d: dict) -> dict:
    return {**{k: v for k, v in d.items() if k != "requests"}, "requests": [_request_compact(r) for r in d["requests"][:40]]}


def _requests_summary(d: dict, a: dict) -> str:
    n = len(d["requests"])
    by = {}
    for r in d["requests"]:
        by[r["status"]] = by.get(r["status"], 0) + 1
    detail = ", ".join(f"{v} {k.lower()}" for k, v in sorted(by.items()))
    return f"{n} request{'s' if n != 1 else ''}" + (f" ({detail})" if detail else "")


async def _requests(env: ToolEnv, a: dict) -> dict:
    scope = a.get("scope") or "mine"
    if scope == "mine":
        rows = await _call(env.gateway.get("/leaves/my", status=a.get("status")))
        start, end = a.get("start_date"), a.get("end_date")
        rows = [r for r in rows if (not start or str(r["end_date"]) >= start) and (not end or str(r["start_date"]) <= end)]
    else:
        target = await resolve_employee(env, a.get("employee"))
        rows = await _call(env.gateway.get("/leaves", status=a.get("status"), start=a.get("start_date"), end=a.get("end_date"),
                                           employee_id=target["id"] if target else None))
    return {"scope": scope, "requests": rows}


async def _pending(env: ToolEnv, a: dict) -> dict:
    rows = await _call(env.gateway.get("/approvals/pending"))
    return {"requests": rows}


def _pending_summary(d: dict, a: dict) -> str:
    mine = [r for r in d["requests"] if r.get("awaiting_me")]
    other = len(d["requests"]) - len(mine)
    s = f"{len(mine)} awaiting your approval"
    return s + (f", {other} more visible to HR" if other else "")


async def _search(env: ToolEnv, a: dict) -> dict:
    rows = await _call(env.gateway.get("/employees", q=a["query"]))
    return {"query": a["query"], "employees": rows[:25]}


def _search_compact(d: dict) -> dict:
    return {"query": d["query"], "employees": [{**_brief(e), "manager": (e.get("manager") or {}).get("full_name")} for e in d["employees"]]}


async def _team(env: ToolEnv, a: dict) -> dict:
    target = await resolve_employee(env, a.get("employee"))
    emp_id = target["id"] if target else (await _call(env.gateway.me()))["id"]
    return await _call(env.gateway.get(f"/employees/{emp_id}/team"))


def _team_compact(d: dict) -> dict:
    return {"manager": (d.get("manager") or {}).get("full_name"), "peers": [p["full_name"] for p in d["peers"]],
            "direct_reports": [p["full_name"] for p in d["direct_reports"]]}


async def _report(env: ToolEnv, a: dict) -> dict:
    return await _call(env.gateway.get("/reports/utilization", year=a.get("year") or date.today().year))


def _report_compact(d: dict) -> dict:
    rows = d["rows"]
    by_type: dict[str, dict] = {}
    for r in rows:
        t = by_type.setdefault(r["leave_type"], {"credited": 0.0, "used": 0.0, "pending": 0.0})
        for k in t:
            t[k] += r[k] or 0
    top = sorted((r for r in rows if r["used"]), key=lambda r: -(r["utilization_pct"] or 0))[:10]
    return {"employees": len({r["employee"] for r in rows}), "rows": len(rows), "by_leave_type": by_type,
            "highest_utilization": [{k: r[k] for k in ("employee", "leave_type", "used", "credited", "utilization_pct")} for r in top]}


async def _org(env: ToolEnv, a: dict) -> dict:
    return await _call(env.gateway.get("/dashboard/admin"))


def _org_compact(d: dict) -> dict:
    return {
        "headcount": d["headcount"], "departments": d["departments"],
        "on_leave_today": [{"name": p["full_name"], "label": p.get("label")} for p in d["on_leave_today"]],
        "wfh_today": [p["full_name"] for p in d["wfh_today"]],
        "pending": d["pending"],
        "leave_days_by_type": [{"name": t["name"], "code": t["code"], "days": t["days"]} for t in d["leave_by_type"] if t["days"]],
        "upcoming_holidays": [{"date": str(h["date"]), "name": h["name"], "country": h.get("country_code")} for h in d["upcoming_holidays"]],
    }


async def _get_request(env: ToolEnv, a: dict) -> dict:
    return await _call(env.gateway.get(f"/leaves/{a['request_id']}"))


# ---- write tools (only ever executed after human approval) -------------------

async def _create(env: ToolEnv, a: dict) -> dict:
    lt = await resolve_leave_type(env, a["leave_type"])
    # LeaveDesk validates the reason (minimum length) and the CC list (company addresses only).
    body = {"leave_type_id": lt["id"], "start_date": a["start_date"], "end_date": a["end_date"], "duration_type": a.get("duration") or "FULL_DAY",
            "reason": a["reason"], "cc_emails": a.get("cc_emails") or []}
    if body["duration_type"] == "HALF_DAY":
        body["half_day_session"] = a.get("half_day_session") or "FIRST_HALF"
    return await _call(env.gateway.post("/leaves", body))


async def _cancel(env: ToolEnv, a: dict) -> dict:
    return await _call(env.gateway.post(f"/leaves/{a['request_id']}/cancel", {"reason": a.get("reason")}))


async def _decide(env: ToolEnv, a: dict) -> dict:
    kind = (a.get("kind") or "LEAVE").lower()
    return await _call(env.gateway.post(f"/approvals/{kind}/{a['request_id']}/{a['decision']}", {"comment": a.get("comment")}))


_EMPLOYEE_ARG = _opt("string", "Another person's name, only when the user asks about someone else. Omit (null) for the signed-in user - never ask for their ID.")
_YEAR_ARG = _opt("integer", "Calendar year; null for the current year")
_LEAVE_TYPE_DESC = "Leave type in plain words or code, e.g. 'casual', 'sick', 'annual', 'CASUAL'. Resolved against the user's country-specific leave types."
_STATUS = ["PENDING", "APPROVED", "REJECTED", "CANCELLED"]

SPECS: list[ToolSpec] = [
    ToolSpec(
        "get_employee_profile", "employee.get_profile", "Employee profile",
        "Profile of the signed-in employee (role, country, department, manager, holiday calendar), or of a named colleague.",
        {"employee": _EMPLOYEE_ARG}, _profile,
        lambda d, a: f"{d['full_name']} · {d.get('designation') or '—'} · {d.get('country_code') or '—'}", _profile_compact,
    ),
    ToolSpec(
        "get_leave_balance", "leave.get_balance", "Leave balance",
        "Leave balances (credited, used, pending, available days) per leave type for a year. Optionally one leave type. "
        "Other people's balances are only visible to their managers and HR.",
        {"leave_type": _opt("string", _LEAVE_TYPE_DESC + " Null for all types."), "year": _YEAR_ARG, "employee": _EMPLOYEE_ARG},
        _balance, _balance_summary, _balance_compact,
    ),
    ToolSpec(
        "get_leave_types", "leave.get_types", "Leave types",
        "The leave types and their configured rules for the user's country: quota, accrual, carry-forward limit, notice period, "
        "maximum consecutive days, half-day and backdating rules.",
        {}, _leave_types, lambda d, a: f"{len(d['leave_types'])} leave types for {d['country'] or 'your country'}", _leave_types_compact,
    ),
    ToolSpec(
        "get_holidays", "holiday.get_calendar", "Holiday calendar",
        "Public and optional holidays from the user's own (country) holiday calendar, for a date range or a whole year.",
        {"start_date": _opt("string", "ISO date (YYYY-MM-DD) range start"), "end_date": _opt("string", "ISO date (YYYY-MM-DD) range end"), "year": _YEAR_ARG},
        _holidays, _holidays_summary, _holidays_compact,
    ),
    ToolSpec(
        "get_team_calendar", "calendar.get_team_calendar", "Team calendar",
        "Who is on leave or working from home in a date range (pending and approved), plus holidays. Scope 'team' = manager, peers and reports.",
        {"start_date": _req("string", "ISO date (YYYY-MM-DD)"), "end_date": _req("string", "ISO date (YYYY-MM-DD)"),
         "scope": _opt("string", "team (default), department or company", ["team", "department", "company"])},
        _team_calendar, _team_calendar_summary, _team_calendar_compact,
    ),
    ToolSpec(
        "calculate_leave_days", "leave.calculate_days", "Leave calculation",
        "Dry-run a leave application with LeaveDesk's own rules: working days after weekends and holidays, balance before/after, and "
        "whether it is allowed (notice period, max consecutive days, overlaps, balance). Nothing is submitted.",
        {"leave_type": _req("string", _LEAVE_TYPE_DESC), "start_date": _req("string", "ISO date (YYYY-MM-DD)"), "end_date": _req("string", "ISO date (YYYY-MM-DD)"),
         "duration": _opt("string", "FULL_DAY (default) or HALF_DAY (single date only)", ["FULL_DAY", "HALF_DAY"]),
         "half_day_session": _opt("string", "For HALF_DAY: FIRST_HALF or SECOND_HALF", ["FIRST_HALF", "SECOND_HALF"]),
         "exclude_request_id": _opt("integer", "When checking a change to an existing request, that request's id")},
        _calculate, _calculate_summary,
    ),
    ToolSpec(
        "get_leave_policy", "policy.get_policy", "Policy retriever",
        "Search the company's HR policy documents (leave, carry forward, casual, sick, holiday, maternity, paternity, WFH and "
        "country policies). Returns the matching sections with document and section numbers to cite. Filtered to the user's country.",
        {"query": _req("string", "What to look up, in plain words"), "leave_type": _opt("string", _LEAVE_TYPE_DESC + " Optional focus.")},
        _policy, _policy_summary, _policy_compact,
    ),
    ToolSpec(
        "get_leave_history", "leave.get_history", "Leave history",
        "Leave requests of the user (or, for managers/HR, of a named report) for a year, with status.",
        {"year": _YEAR_ARG, "status": _opt("string", "Filter by status", _STATUS), "employee": _EMPLOYEE_ARG},
        _history, _requests_summary, _requests_compact,
    ),
    ToolSpec(
        "get_leave_requests", "leave.get_requests", "Leave requests",
        "List leave requests. scope 'mine' = the user's own requests (use this to find a request to cancel); 'team' = requests the "
        "user may see as a manager or HR (backend-scoped). Optional status and date filters.",
        {"scope": _opt("string", "mine (default) or team", ["mine", "team"]), "status": _opt("string", "Filter by status", _STATUS),
         "start_date": _opt("string", "ISO date (YYYY-MM-DD): requests ending on/after"), "end_date": _opt("string", "ISO date (YYYY-MM-DD): requests starting on/before"),
         "employee": _EMPLOYEE_ARG},
        _requests, _requests_summary, _requests_compact,
    ),
    ToolSpec(
        "get_pending_approvals", "leave.get_pending_approvals", "Pending approvals",
        "Leave and WFH requests waiting for the user's decision (managers and HR). Returns an empty list for everyone else.",
        {}, _pending, _pending_summary, lambda d: {"requests": [_request_compact(r) for r in d["requests"]]}, audience="approver",
    ),
    ToolSpec(
        "search_employees", "employee.search", "Directory search",
        "Search the company directory by name, email or employee code.",
        {"query": _req("string", "Name, email or code")}, _search, lambda d, a: f"{len(d['employees'])} match(es) for '{d['query']}'", _search_compact,
    ),
    ToolSpec(
        "get_team_members", "employee.get_team", "Team members",
        "The manager, peers and direct reports of the user (or a named colleague).",
        {"employee": _EMPLOYEE_ARG}, _team,
        lambda d, a: f"{len(d['direct_reports'])} direct report(s), {len(d['peers'])} peer(s)", _team_compact,
    ),
    ToolSpec(
        "get_leave_report", "report.get_utilization", "Utilization report",
        "Leave utilization per employee and leave type for a year. Managers see their reporting tree, HR sees everyone.",
        {"year": _YEAR_ARG}, _report, lambda d, a: f"{len(d['rows'])} rows", _report_compact, audience="approver",
    ),
    ToolSpec(
        "get_org_overview", "report.get_org_overview", "Organization overview",
        "HR/Admin only: headcount, who is on leave or WFH today, pending requests, leave taken by type, upcoming holidays in all countries.",
        {}, _org, lambda d, a: f"{d['headcount']} employees · {len(d['on_leave_today'])} on leave today · {d['pending_total']} pending",
        _org_compact, audience="hr",
    ),
    ToolSpec(
        "get_leave_request", "leave.get_request", "Leave request",
        "One leave request by id, with its approval history.",
        {"request_id": _req("integer", "Leave request id")}, _get_request,
        lambda d, a: f"#{d['id']} {d['leave_type']['name']} {d['start_date']}→{d['end_date']} · {d['status']}", _request_compact,
    ),
    ToolSpec(
        "create_leave_request", "leave.create_request", "Submit leave request",
        "Submit a leave request for the signed-in user. Requires human approval first.",
        {"leave_type": _req("string", _LEAVE_TYPE_DESC), "start_date": _req("string", "ISO date (YYYY-MM-DD)"), "end_date": _req("string", "ISO date (YYYY-MM-DD)"),
         "duration": _opt("string", "FULL_DAY or HALF_DAY", ["FULL_DAY", "HALF_DAY"]),
         "half_day_session": _opt("string", "FIRST_HALF or SECOND_HALF", ["FIRST_HALF", "SECOND_HALF"]),
         "reason": _req("string", f"Why the leave is needed, in the employee's words: at least {LEAVE_REASON_MIN_LENGTH} characters"),
         "cc_emails": {"anyOf": [{"type": "array", "items": {"type": "string", "format": "email"}}, {"type": "null"}],
                       "description": f"Company email addresses to copy on the request, its decision and any cancellation (up to {LEAVE_MAX_CC})"}},
        _create, lambda d, a: f"Created request #{d['id']} · {d['status']}" + (f" · CC {len(d['cc_emails'])}" if d.get("cc_emails") else ""),
        _request_compact, write=True,
    ),
    ToolSpec(
        "cancel_leave_request", "leave.cancel_request", "Cancel leave request",
        "Cancel one of the user's own leave requests. Requires human approval first.",
        {"request_id": _req("integer", "Leave request id"), "reason": _opt("string", "Reason")},
        _cancel, lambda d, a: f"Request #{d['id']} · {d['status']}", _request_compact, write=True,
    ),
    ToolSpec(
        "decide_request", "leave.decide_request", "Approve / reject request",
        "Approve or reject a request awaiting the user's decision (managers/HR). Requires human approval first.",
        {"kind": _req("string", "LEAVE or WFH", ["LEAVE", "WFH"]), "request_id": _req("integer", "Request id"),
         "decision": _req("string", "approve or reject", ["approve", "reject"]), "comment": _opt("string", "Comment (required to reject)")},
        _decide, lambda d, a: f"{a['decision'].title()}d #{a['request_id']} → {d['outcome']}", lambda d: {"outcome": d["outcome"], "request": _request_compact(d["request"])},
        write=True, audience="approver",
    ),
]
REGISTRY: dict[str, ToolSpec] = {s.name: s for s in SPECS}
BY_MCP_NAME: dict[str, ToolSpec] = {s.mcp_name: s for s in SPECS}


def read_tools() -> list[ToolSpec]:
    return [s for s in SPECS if not s.write]


def validate_args(spec: ToolSpec, args: dict) -> dict:
    """Fill omitted optional arguments with null and validate against the tool schema."""
    full = {k: args.get(k) for k in spec.properties}
    unknown = set(args) - set(spec.properties)
    if unknown:
        raise ToolFailure(f"Unknown argument(s) for {spec.name}: {', '.join(sorted(unknown))}", "invalid")
    try:
        jsonschema.validate(full, spec.schema)
    except jsonschema.ValidationError as exc:
        raise ToolFailure(f"Invalid arguments for {spec.name}: {exc.message}", "invalid") from exc
    return full


async def run_tool(spec: ToolSpec, credential: dict[str, str], args: dict) -> Any:
    """Run a tool directly (used by the executor and by the MCP server)."""
    return await spec.run(ToolEnv(LeaveDeskGateway(credential)), validate_args(spec, args))


# ---- execution ----------------------------------------------------------------

@dataclass
class ToolResult:
    tool: str
    args: dict
    ok: bool
    data: Any = None
    error: dict | None = None
    transport: str = "direct"
    attempts: int = 1
    fallback: bool = False
    duration_ms: int = 0
    summary: str = ""

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def parse_faults(spec: str) -> dict[str, str]:
    out = {}
    for part in (spec or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class McpUnavailable(Exception):
    def __init__(self, message: str, sent: bool = False):
        super().__init__(message)
        self.sent = sent  # True when the request may have reached the server


@dataclass
class ToolExecutor:
    """Runs tools for one agent turn: MCP first (when enabled), direct fallback, retries for transient errors."""

    credential: dict[str, str]
    faults: dict[str, str] = field(default_factory=dict)
    transport: str = "mcp"
    emit: Callable[[dict], None] | None = None
    _mcp_down: bool = False
    _flaky_seen: set = field(default_factory=set)
    _gateway: LeaveDeskGateway | None = None

    def _env(self) -> ToolEnv:
        if self._gateway is None:
            self._gateway = LeaveDeskGateway(self.credential)
        return ToolEnv(self._gateway)

    def _inject(self, name: str) -> None:
        mode = self.faults.get(name)
        if mode == "error":
            raise ToolFailure(f"{name} failed: LeaveDesk API returned 503 (injected fault)", "unavailable", 503, retryable=True)
        if mode == "flaky" and name not in self._flaky_seen:
            self._flaky_seen.add(name)
            raise ToolFailure(f"{name} failed: connection reset (injected fault)", "unavailable", retryable=True)

    async def _via_mcp(self, spec: ToolSpec, args: dict) -> Any:
        from .mcp_client import call_mcp_tool

        if self.faults.get("mcp") == "down":
            raise McpUnavailable("LeaveDesk MCP server unavailable (injected fault)")
        return await call_mcp_tool(spec.mcp_name, args, self.credential)

    def _note(self, event: dict) -> None:
        if self.emit:
            self.emit(event)

    async def call(self, name: str, args: dict, call_id: str = "") -> ToolResult:
        started = time.perf_counter()
        spec = REGISTRY.get(name)
        if spec is None:
            return ToolResult(name, args, False, error={"kind": "invalid", "message": f"Unknown tool {name}"}, summary="Unknown tool")
        try:
            args = validate_args(spec, args)
        except ToolFailure as exc:
            return ToolResult(name, args, False, error=exc.to_dict(), summary=str(exc))

        s = get_ai_settings()
        max_attempts = 1 + (s.tool_retries if not spec.write else 0)
        attempt, fallback, transport = 0, False, "direct"
        last: ToolFailure | None = None
        while attempt < max_attempts:
            attempt += 1
            transport = "mcp" if self.transport == "mcp" and not self._mcp_down else "direct"
            try:
                self._inject(name)
                if transport == "mcp":
                    try:
                        data = await self._via_mcp(spec, args)
                    except McpUnavailable as exc:
                        self._mcp_down = True
                        if exc.sent and spec.write:
                            # The write may have reached LeaveDesk: never resend it blindly.
                            raise ToolFailure("Lost contact with the LeaveDesk MCP server after sending the request; "
                                              "the outcome is being verified", "unavailable") from exc
                        fallback, transport = True, "direct"
                        self._note({"type": "fallback", "call_id": call_id, "tool": name, "summary": f"MCP unavailable ({exc}); using the REST API"})
                        data = await spec.run(self._env(), args)
                else:
                    data = await spec.run(self._env(), args)
                result = ToolResult(name, args, True, data, transport=transport, attempts=attempt, fallback=fallback)
                result.summary = spec.summarize(data, args)
                break
            except ToolFailure as exc:
                last = exc
            except GatewayError as exc:
                last = ToolFailure.from_gateway(exc)
                if spec.write and exc.connect:
                    last.retryable = True  # never reached the API, so a retry cannot double-submit
                    max_attempts = max(max_attempts, 2)
            except Exception as exc:  # unexpected tool bug: report, don't crash the graph
                logger.exception("Tool %s crashed", name)
                last = ToolFailure(f"{name} failed unexpectedly: {exc.__class__.__name__}", "error")
            if not last.retryable or attempt >= max_attempts:
                result = ToolResult(name, args, False, error=last.to_dict(), transport=transport, attempts=attempt, fallback=fallback,
                                    summary=str(last))
                break
            self._note({"type": "retry", "call_id": call_id, "tool": name, "attempt": attempt, "summary": f"{last} - retrying"})
            await asyncio.sleep(0.15 * attempt)
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        logger.info("tool=%s ok=%s transport=%s attempts=%d ms=%d", name, result.ok, result.transport, result.attempts, result.duration_ms)
        return result

    async def call_many(self, calls: list[dict]) -> list[ToolResult]:
        return list(await asyncio.gather(*(self.call(c["tool"], c["args"], c.get("id", "")) for c in calls)))


def compact_for_llm(result: dict) -> str:
    """Tool result as the model sees it: trimmed to relevant fields, no contact details."""
    spec = REGISTRY.get(result["tool"])
    if not result["ok"]:
        return json.dumps({"error": result["error"]})
    try:
        data = spec.compact(result["data"]) if spec else result["data"]
    except Exception:  # compaction must never hide the result
        data = result["data"]
    return json.dumps(data, default=str)
