"""Planning and result analysis shared by both brains.

- `plan`: which information an intent needs (and whether it must ask the user first).
- `rule_calls`: the deterministic tool selection used by the rule brain, and to force required
  steps (e.g. the dry-run before any leave submission) whatever the brain chose.
- `analyze_results`: turns tool results into observations (eligibility, conflicts, matching
  request...), re-plans when results call for it and decides where the graph goes next.
- `prepare_action`: the write action shown to the user for approval.

None of this is business logic: LeaveDesk's API decides eligibility, balances and permissions.
This module only combines what the API returned.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from ..schemas import LEAVE_MAX_CC, LEAVE_REASON_MIN_LENGTH
from .context import AgentContext
from .dates import describe_range, week_start
from .nlu import ACTION_INTENTS, DATE_INTENTS, EMAIL

NEED_TOOLS = {
    "employee_profile": "get_employee_profile",
    "leave_balance": "get_leave_balance",
    "leave_types": "get_leave_types",
    "holidays": "get_holidays",
    "leave_policy": "get_leave_policy",
    "team_calendar": "get_team_calendar",
    "leave_calculation": "calculate_leave_days",
    "leave_history": "get_leave_history",
    "leave_requests": "get_leave_requests",
    "pending_approvals": "get_pending_approvals",
    "employee_search": "search_employees",
    "team_members": "get_team_members",
    "leave_report": "get_leave_report",
    "org_overview": "get_org_overview",
    "cc_recipients": "search_employees",  # names to copy on a leave application, looked up in the directory
}
INTERNAL_NEEDS = {"cc_recipients"}  # planned by the system itself, never proposed by a brain
TOOL_NEEDS = {v: k for k, v in NEED_TOOLS.items() if k not in INTERNAL_NEEDS}
NEED_LABELS = {
    "employee_profile": "Employee profile", "leave_balance": "Leave balance", "leave_types": "Leave types",
    "holidays": "Holiday calendar", "leave_policy": "Leave policy", "team_calendar": "Team calendar",
    "leave_calculation": "Leave calculation", "leave_history": "Leave history", "leave_requests": "Leave requests",
    "pending_approvals": "Pending approvals", "employee_search": "Directory", "team_members": "Team members",
    "leave_report": "Utilization report", "org_overview": "Organization overview", "cc_recipients": "CC recipients",
}
BASE_NEEDS = {
    "leave_balance": ["leave_balance"],
    "holidays": ["holidays"],
    "leave_eligibility": ["leave_balance", "holidays", "leave_policy", "team_calendar", "leave_calculation"],
    "apply_leave": ["leave_balance", "holidays", "leave_policy", "team_calendar", "leave_calculation"],
    "cancel_leave": ["leave_requests"],
    "leave_history": ["leave_history"],
    "leave_requests": ["leave_requests"],
    "policy_question": ["leave_policy"],
    "team_calendar": ["team_calendar"],
    "pending_approvals": ["pending_approvals"],
    "approve_request": ["pending_approvals"],
    "reject_request": ["pending_approvals"],
    "employee_lookup": ["employee_search"],
    "leave_report": ["leave_report"],
    "org_overview": ["org_overview"],
    "profile": ["employee_profile"],
    "help": [],
    "unknown": [],
}
# Steps that always run for an intent, whichever brain plans it (safety, not optimisation).
REQUIRED_NEEDS = {
    "leave_eligibility": {"leave_calculation"},
    "apply_leave": {"leave_calculation"},
    "cancel_leave": {"leave_requests"},
    "approve_request": {"pending_approvals"},
    "reject_request": {"pending_approvals"},
}
_RULE_QUESTION = re.compile(r"carry|notice|how many|per year|quota|consecutive|half|backdat|retro|encash|lapse|accru|advance", re.I)
ACTIVE = ("PENDING", "APPROVED")


def required_needs(intent: dict) -> set[str]:
    """Steps that must run whatever the brain chooses. Without a leave type, the dry run needs the
    user's leave types to know which types to check."""
    req = set(REQUIRED_NEEDS.get(intent["type"], ()))
    if intent["type"] in DATE_INTENTS and not intent.get("leave_type"):
        req.add("leave_types")
    if intent["type"] == "apply_leave" and cc_names(intent):
        req.add("cc_recipients")  # people named for CC must be resolved to their directory addresses
    return req


def cc_names(intent: dict) -> list[str]:
    return [c for c in intent.get("cc") or [] if not EMAIL.fullmatch(c)]


def reason_ok(reason: str | None) -> bool:
    return len((reason or "").strip()) >= LEAVE_REASON_MIN_LENGTH


def _need(name: str, why: str = "") -> dict:
    return {"need": name, "label": NEED_LABELS.get(name, name), "status": "pending", "rounds": 0, "why": why}


def plan(intent: dict, ctx: AgentContext) -> dict:
    t = intent["type"]
    proposed = [n for n in intent.get("needs") or [] if n in NEED_TOOLS and n not in INTERNAL_NEEDS]
    names = proposed or list(BASE_NEEDS.get(t, []))
    if t == "policy_question" and not proposed and (intent.get("leave_type") or _RULE_QUESTION.search(intent.get("query") or "")):
        names.append("leave_types")  # ground the answer in the configured rules as well as the document
    if t == "unknown" and not proposed and QUESTION.search(intent.get("query") or ""):
        names.append("leave_policy")  # an unrecognised question may still be answered by an HR policy
    for required in sorted(required_needs(intent)):
        if required not in names:
            names.append(required)
    needs = [_need(n) for n in dict.fromkeys(names)]

    clarify = None
    if t in DATE_INTENTS and not intent.get("start_date"):
        clarify = date_question(intent, ctx)
    elif t == "employee_lookup" and not (intent.get("employee") or "").strip():
        clarify = {"missing": "employee", "question": "Who would you like me to look up?", "suggestions": []}
    return {"needs": needs, "clarify": clarify}


def date_question(intent: dict, ctx: AgentContext) -> dict:
    w = intent.get("window")
    if w:
        s, e = date.fromisoformat(w["start"]), date.fromisoformat(w["end"])
        label = w.get("label") or "then"
        suggestions = []
        if (e - s).days == 6 and s.weekday() == 0:
            wd = [d for d in range(7) if d not in ctx.weekend_days]
            names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            first, last = names[wd[0]], names[wd[-1]]
            suggestions = [f"{first} to {last}", f"{first} to {names[wd[min(2, len(wd) - 1)]]}", f"Just {first}"]
        return {
            "missing": "dates",
            "window": w,
            "question": f"Which dates {label} would you like to take leave? ({describe_range(s, e)})",
            "suggestions": suggestions,
        }
    nxt = week_start(ctx.today) + timedelta(days=7)
    return {
        "missing": "dates",
        "window": None,
        "question": "Which dates would you like to take leave?",
        "suggestions": ["Tomorrow", f"Next Monday ({nxt.strftime('%d %b')})", "Monday to Wednesday next week"],
    }


# ---- tool selection (rule brain, and forced steps) ------------------------------

def _range(intent: dict, ctx: AgentContext, default_days: int) -> tuple[str, str]:
    if intent.get("start_date"):
        return intent["start_date"], intent["end_date"] or intent["start_date"]
    if intent.get("window"):
        return intent["window"]["start"], intent["window"]["end"]
    return ctx.today.isoformat(), (ctx.today + timedelta(days=default_days)).isoformat()


def policy_query(intent: dict, broaden: bool = False) -> str:
    t = intent["type"]
    if t in DATE_INTENTS:
        # Short and focused: each policy section only covers one or two of these terms.
        if broaden:
            return "leave notice period approval"
        return f"{intent['leave_type']} leave notice consecutive days" if intent.get("leave_type") else "leave notice period approval"
    query = intent.get("query") or "leave policy"
    if broaden:  # drop the question words and the leave-type focus
        return re.sub(r"\b(can|could|may|i|my|me|do|does|what|is|are|the|a|an|how|who|when)\b", " ", query, flags=re.I).strip() or query
    return query


QUESTION = re.compile(r"\?\s*$|^\s*(what|how|when|where|who|which|why|is|are|can|could|do|does|am|will|should)\b", re.I)


def candidate_types(leave_types: list[dict], include_unpaid: bool = False) -> list[dict]:
    """Leave types worth evaluating when the user did not name one: paid, quota-based, not sick leave."""
    paid = [t for t in leave_types if t["is_paid"] and not t["is_unlimited"] and "sick" not in (t["name"] + t["code"]).lower()]
    extra = [t for t in leave_types if include_unpaid and not t["is_paid"]]
    return (paid + extra)[:4]


def result_for(results: list[dict], tool: str) -> dict | None:
    for r in reversed(results):
        if r["tool"] == tool:
            return r
    return None


def call_for(need: dict, intent: dict, ctx: AgentContext) -> dict | None:
    n, t = need["need"], intent["type"]
    tool = NEED_TOOLS[n]
    if n == "employee_profile":
        args = {"employee": intent.get("employee")}
    elif n == "leave_balance":
        year = intent.get("year") or (int(intent["start_date"][:4]) if intent.get("start_date") else None)
        args = {"leave_type": intent.get("leave_type") if t == "leave_balance" else None, "year": year,
                "employee": intent.get("employee") if t == "leave_balance" else None}
    elif n == "leave_types":
        args = {}
    elif n == "holidays":
        if t == "holidays" and not intent.get("start_date") and not intent.get("window") and intent.get("year"):
            args = {"start_date": None, "end_date": None, "year": intent["year"]}
        else:
            default_end = (date(ctx.today.year, 12, 31) - ctx.today).days
            s, e = _range(intent, ctx, default_end)
            args = {"start_date": s, "end_date": e, "year": None}
    elif n == "leave_policy":
        args = {"query": policy_query(intent, need.get("broaden", False)), "leave_type": None if need.get("broaden") else intent.get("leave_type")}
    elif n == "team_calendar":
        s, e = _range(intent, ctx, 6)
        args = {"start_date": s, "end_date": e, "scope": intent.get("scope")}
    elif n == "leave_history":
        args = {"year": intent.get("year"), "status": intent.get("status"), "employee": intent.get("employee")}
    elif n == "leave_requests":
        if t == "cancel_leave":
            args = {"scope": "mine", "status": None, "start_date": None, "end_date": None, "employee": None}
        else:
            team = bool(intent.get("employee")) or intent.get("scope") in ("team", "department", "company")
            s, e = (intent.get("start_date"), intent.get("end_date")) if intent.get("start_date") else (None, None)
            args = {"scope": "team" if team else "mine", "status": intent.get("status"), "start_date": s, "end_date": e,
                    "employee": intent.get("employee")}
    elif n == "pending_approvals":
        args = {}
    elif n == "employee_search":
        args = {"query": (intent.get("employee") or intent.get("query") or "").strip()}
    elif n == "team_members":
        args = {"employee": intent.get("employee")}
    elif n in ("leave_report",):
        args = {"year": intent.get("year")}
    elif n == "org_overview":
        args = {}
    else:
        return None
    return {"tool": tool, "args": args, "need": n}


def calculation_calls(intent: dict, results: list[dict], need: dict) -> list[dict] | None:
    """Dry-run calls for the requested leave type, or for each candidate type. None = wait for leave types."""
    base = {"start_date": intent["start_date"], "end_date": intent["end_date"] or intent["start_date"],
            "duration": intent.get("duration") or "FULL_DAY", "half_day_session": intent.get("half_day_session"), "exclude_request_id": None}
    done = {r["args"].get("leave_type") for r in results if r["tool"] == "calculate_leave_days"}
    if intent.get("leave_type"):
        wanted = [intent["leave_type"]]
    else:
        lt = result_for(results, "get_leave_types")
        if lt is None:
            return None
        if not lt["ok"]:
            return []
        wanted = [t["code"] for t in candidate_types(lt["data"]["leave_types"], include_unpaid=need.get("include_unpaid", False))]
    return [{"tool": "calculate_leave_days", "args": {**base, "leave_type": w}, "need": "leave_calculation"} for w in wanted if w not in done]


def cc_calls(intent: dict, results: list[dict]) -> list[dict]:
    done = {r["args"].get("query") for r in results if r.get("need") == "cc_recipients"}
    return [{"tool": "search_employees", "args": {"query": name}, "need": "cc_recipients"} for name in cc_names(intent) if name not in done]


def resolve_cc(intent: dict, results: list[dict], ctx: AgentContext) -> dict:
    """Addresses to copy: typed addresses as given, names matched in the directory. Names with no
    or several matches are reported, not guessed; the user can fix them on the card."""
    emails: list[str] = []
    people: dict[str, str] = {}  # email -> name, for display
    unresolved: list[str] = []
    ambiguous: list[dict] = []
    for item in intent.get("cc") or []:
        if EMAIL.fullmatch(item):
            emails.append(item.lower())
            continue
        r = next((x for x in results if x.get("need") == "cc_recipients" and x["args"].get("query") == item), None)
        if r is None or not r["ok"]:
            unresolved.append(item)
            continue
        rows = r["data"]["employees"]
        exact = [e for e in rows if e["full_name"].lower() == item.lower()]
        firsts = [e for e in rows if e["first_name"].lower() == item.lower()]
        pick = exact if len(exact) == 1 else firsts if len(firsts) == 1 else rows if len(rows) == 1 else []
        if pick:
            emails.append(pick[0]["email"].lower())
            people[pick[0]["email"].lower()] = pick[0]["full_name"]
        elif rows:
            ambiguous.append({"name": item, "options": [e["full_name"] for e in rows[:5]]})
        else:
            unresolved.append(item)
    unique = list(dict.fromkeys(emails))  # LeaveDesk itself drops the applicant's own address
    return {"emails": unique[:LEAVE_MAX_CC], "names": people, "unresolved": unresolved, "ambiguous": ambiguous,
            "dropped": unique[LEAVE_MAX_CC:]}


def rule_calls(state: dict, ctx: AgentContext, only: set[str] | None = None) -> list[dict]:
    intent, results = state["intent"], state.get("results") or []
    calls: list[dict] = []
    for need in state["plan"]:
        if need["status"] != "pending" or (only is not None and need["need"] not in only):
            continue
        if need["need"] == "leave_calculation":
            if not intent.get("start_date"):
                continue
            cc = calculation_calls(intent, results, need)
            calls += cc or []
            continue
        if need["need"] == "cc_recipients":
            calls += cc_calls(intent, results)
            continue
        call = call_for(need, intent, ctx)
        if call:
            calls.append(call)
    for i, c in enumerate(calls):
        c.setdefault("id", f"r{len(results) + i + 1}")
    return calls


# ---- analysis -----------------------------------------------------------------

def _overlaps(r: dict, start: str, end: str) -> bool:
    return str(r["start_date"]) <= end and str(r["end_date"]) >= start


def eligibility(intent: dict, results: list[dict], ctx: AgentContext) -> dict | None:
    calcs = [r for r in results if r["tool"] == "calculate_leave_days" and r["ok"]]
    failed = [r for r in results if r["tool"] == "calculate_leave_days" and not r["ok"]]
    if not intent.get("start_date"):
        return None
    start, end = intent["start_date"], intent["end_date"] or intent["start_date"]
    obs: dict = {"start_date": start, "end_date": end, "range": describe_range(date.fromisoformat(start), date.fromisoformat(end)),
                 "calendar_days": (date.fromisoformat(end) - date.fromisoformat(start)).days + 1}
    if not calcs:
        obs["status"] = "unverified"
        obs["error"] = failed[0]["error"]["message"] if failed else "The leave calculation did not run"
        return obs

    candidates = []
    for r in calcs:
        d = r["data"]
        candidates.append({
            "leave_type": d["leave_type"], "eligible": d["eligible"], "reason": d.get("reason"),
            "total_days": d.get("total_days"), "available": d.get("available"), "balance_after": d.get("balance_after"),
        })
    requested = intent.get("leave_type")
    chosen_calc = None
    if requested:
        chosen_calc = next((r for r in calcs if r["args"]["leave_type"] == requested), calcs[0])
    else:
        chosen_calc = next((r for r in calcs if r["data"]["eligible"]), calcs[0])
    chosen = chosen_calc["data"]
    obs["leave_type"] = chosen["leave_type"]
    obs["candidates"] = candidates
    obs["requested_type"] = requested

    if chosen["eligible"]:
        non_working = chosen.get("non_working") or []
        obs.update(
            status="eligible",
            working_days=chosen["total_days"],
            working_dates=[str(d) for d in chosen.get("working_dates") or []],
            weekends=sum(1 for n in non_working if n["reason"] == "Weekend"),
            holidays=[{"date": str(n["date"]), "name": n["reason"]} for n in non_working if n["reason"] != "Weekend"],
            available=chosen.get("available"),
            balance_after=chosen.get("balance_after"),
        )
    else:
        obs["reason"] = chosen["reason"]
        all_off = all("weekends or holidays" in (c["reason"] or "") for c in candidates if not c["eligible"]) and not any(c["eligible"] for c in candidates)
        obs["status"] = "holiday_only" if all_off else "not_eligible"
        # Explain every non-working day from the holiday calendar and weekend setting.
        hol = result_for(results, "get_holidays")
        names = {h["date"]: h["name"] for h in (hol["data"]["holidays"] if hol and hol["ok"] else []) if not h.get("is_optional")}
        days = []
        d, e = date.fromisoformat(start), date.fromisoformat(end)
        while d <= e:
            if d.isoformat() in names:
                days.append({"date": d.isoformat(), "name": names[d.isoformat()]})
            elif d.weekday() in ctx.weekend_days:
                days.append({"date": d.isoformat(), "name": "Weekend"})
            d += timedelta(days=1)
        obs["off_days"] = days
        obs["holidays"] = [x for x in days if x["name"] != "Weekend"]
        obs["alternatives"] = [c for c in candidates if c["eligible"]]

    cal = result_for(results, "get_team_calendar")
    if cal and cal["ok"]:
        me = cal["data"]["me_id"]
        span = (obs.get("working_dates") or [start])[0], (obs.get("working_dates") or [end])[-1]
        conflicts = [
            {"employee": r["employee"]["full_name"], "leave_type": r["leave_type"]["name"], "start_date": str(r["start_date"]),
             "end_date": str(r["end_date"]), "status": r["status"]}
            for r in cal["data"]["leaves"] if r["employee"]["id"] != me and _overlaps(r, span[0], span[1])
        ]
        own = [r for r in cal["data"]["leaves"] if r["employee"]["id"] == me and _overlaps(r, start, end)]
        obs["conflicts"] = conflicts
        obs["team_checked"] = True
        obs["own_overlaps"] = [{"id": r["id"], "start_date": str(r["start_date"]), "end_date": str(r["end_date"]), "status": r["status"]} for r in own]
    else:
        obs["team_checked"] = False
    return obs


def match_requests(intent: dict, results: list[dict], ctx: AgentContext) -> dict:
    t = intent["type"]
    if t == "cancel_leave":
        res = result_for(results, "get_leave_requests")
        rows = res["data"]["requests"] if res and res["ok"] else []
        today = ctx.today.isoformat()
        pool = [r for r in rows if r["status"] in ACTIVE and (r["status"] == "PENDING" or str(r["start_date"]) > today or ctx.is_hr)]
    else:
        res = result_for(results, "get_pending_approvals")
        rows = res["data"]["requests"] if res and res["ok"] else []
        pool = [r for r in rows if r.get("awaiting_me") or r.get("can_override")]
    matches = pool
    if intent.get("request_id"):
        matches = [r for r in pool if r["id"] == intent["request_id"]]
        missing = not matches and any(r["id"] == intent["request_id"] for r in rows)
        return {"matches": matches, "pool": len(pool), "not_actionable": missing, "loaded": bool(res and res["ok"])}
    if intent.get("employee"):
        name = intent["employee"].lower()
        matches = [r for r in matches if name in r["employee"]["full_name"].lower()]
    if intent.get("start_date"):
        matches = [r for r in matches if _overlaps(r, intent["start_date"], intent["end_date"] or intent["start_date"])]
    if intent.get("leave_type") and t == "cancel_leave":
        matches = [r for r in matches if intent["leave_type"] in (r["leave_type"]["name"] + r["leave_type"]["code"]).lower()] or matches
    return {"matches": matches, "pool": len(pool), "not_actionable": False, "loaded": bool(res and res["ok"])}


def _request_label(r: dict) -> str:
    what = r["leave_type"]["name"] if r.get("leave_type") else "WFH"
    who = f"{r['employee']['full_name']} · " if r.get("employee") else ""
    rng = describe_range(date.fromisoformat(str(r["start_date"])), date.fromisoformat(str(r["end_date"])))
    return f"#{r['id']} {who}{what}, {rng}"


def analyze_results(state: dict, ctx: AgentContext, max_rounds: int) -> dict:
    intent, results = state["intent"], state.get("results") or []
    needs = [dict(n) for n in state["plan"]]
    by_tool: dict[str, list[dict]] = {}
    for r in results:
        by_tool.setdefault(r["tool"], []).append(r)

    for n in needs:
        if n["status"] != "pending":
            continue
        tool = NEED_TOOLS[n["need"]]
        rs = [r for r in by_tool.get(tool, []) if r.get("need", TOOL_NEEDS.get(tool)) == n["need"]]
        if n["need"] == "leave_calculation":
            if not intent.get("start_date"):
                n["status"] = "skipped"
                continue
            pending_calls = calculation_calls(intent, results, n)
            if pending_calls:
                continue
            if pending_calls is None and not rs:
                continue  # waiting for leave types
            if not rs:
                n["status"] = "failed" if pending_calls == [] and result_for(results, "get_leave_types") else "skipped"
                continue
            ok = [r for r in rs if r["ok"]]
            if ok and not any(r["data"]["eligible"] for r in ok) and not intent.get("leave_type") and not n.get("include_unpaid"):
                if all("balance" in (r["data"]["reason"] or "").lower() for r in ok):
                    n["include_unpaid"] = True  # paid leave exhausted: also check unpaid leave
                    continue
            n["status"] = "done" if ok else "failed"
            continue
        if n["need"] == "cc_recipients":
            if not cc_calls(intent, results):  # every name has been looked up
                n["status"] = "done"
            continue
        if not rs:
            continue
        last = rs[-1]
        if not last["ok"]:
            n["status"] = "failed"
        elif n["need"] == "leave_policy" and not last["data"]["sources"] and not n.get("broaden"):
            n["broaden"] = True  # nothing relevant: search once more with a broader query
        else:
            n["status"] = "done"

    obs: dict = {}
    failures = [{"tool": r["tool"], "label": NEED_LABELS.get(r.get("need") or "", r["tool"]), **r["error"]} for r in results if not r["ok"]]
    obs["failures"] = failures
    if intent["type"] in DATE_INTENTS:
        obs["eligibility"] = eligibility(intent, results, ctx)
    policy = [r for r in results if r["tool"] == "get_leave_policy" and r["ok"]]
    seen, sources = set(), []
    for r in policy:
        for s in r["data"]["sources"]:
            if s["chunk_id"] not in seen:
                seen.add(s["chunk_id"])
                sources.append(s)
    obs["sources"] = sources[:5]

    clarify = None
    for f in failures:
        if f["kind"] == "ambiguous" and f.get("options"):
            clarify = {"missing": "employee" if "people" in f["message"] else "leave_type", "question": f"{f['message']}. Which one did you mean?",
                       "suggestions": f["options"][:5]}
    if intent["type"] == "apply_leave":
        obs["cc"] = resolve_cc(intent, results, ctx)
        e = obs.get("eligibility") or {}
        if e.get("status") == "eligible" and not reason_ok(intent.get("reason")) and not clarify:
            # LeaveDesk requires a written reason: ask for it once the dates are known to work.
            clarify = {"missing": "reason", "question": reason_question(e, intent.get("reason")), "suggestions": []}
    if intent["type"] in ("cancel_leave", "approve_request", "reject_request"):
        m = match_requests(intent, results, ctx)
        obs["matches"] = m
        if len(m["matches"]) > 1 and not clarify:
            verb = {"cancel_leave": "cancel", "approve_request": "approve", "reject_request": "reject"}[intent["type"]]
            clarify = {"missing": "choice", "question": f"Which request would you like to {verb}?",
                       "suggestions": [_request_label(r) for r in m["matches"][:5]]}

    rounds = state.get("iteration", 0)
    pending = [n for n in needs if n["status"] == "pending"]
    if pending and rounds >= max_rounds:
        for n in pending:
            n["status"] = "skipped"
        pending = []
    if pending:
        route = "select"
    elif clarify:
        route = "clarify"
    elif intent["type"] in ACTION_INTENTS and action_ready(intent, obs):
        route = "action"
    else:
        route = "respond"
    return {"plan": needs, "observations": obs, "route": route, "clarify": clarify}


def reason_question(e: dict, reason: str | None) -> str:
    days = e["working_days"]
    text = f"You can take **{e['leave_type']['name']}** for **{e['range']}** ({days:g} working day{'s' if days != 1 else ''}"
    if e.get("balance_after") is not None:
        text += f", {e['balance_after']:g} days left after"
    text += "). "
    given = (reason or "").strip()
    if given:
        return text + (f"LeaveDesk needs a reason of at least {LEAVE_REASON_MIN_LENGTH} characters for your approver, and "
                       f"\"{given}\" is {len(given)}. Could you add a little more detail?")
    return text + f"What's the reason for this leave? LeaveDesk needs at least {LEAVE_REASON_MIN_LENGTH} characters, written for your approver."


def action_ready(intent: dict, obs: dict) -> bool:
    t = intent["type"]
    if t == "apply_leave":
        e = obs.get("eligibility") or {}
        return e.get("status") == "eligible" and reason_ok(intent.get("reason"))
    m = obs.get("matches") or {}
    return len(m.get("matches") or []) == 1


# ---- actions ------------------------------------------------------------------

def prepare_action(state: dict, ctx: AgentContext) -> dict:
    intent, obs = state["intent"], state["observations"]
    action_id = uuid.uuid4().hex[:12]
    t = intent["type"]
    if t == "apply_leave":
        e = obs["eligibility"]
        lt = e["leave_type"]
        options = [
            {"code": c["leave_type"]["code"], "name": c["leave_type"]["name"], "total_days": c["total_days"], "balance_after": c["balance_after"]}
            for c in e["candidates"] if c["eligible"]
        ]
        fields = [
            {"label": "Dates", "value": e["range"]},
            {"label": "Working days", "value": f"{e['working_days']:g}"},
            {"label": "Leave type", "value": lt["name"]},
        ]
        if e.get("balance_after") is not None:
            fields.append({"label": "Balance after", "value": f"{e['balance_after']:g} days"})
        if intent.get("duration") == "HALF_DAY":
            fields.insert(1, {"label": "Session", "value": "First half" if intent.get("half_day_session") != "SECOND_HALF" else "Second half"})
        cc = obs.get("cc") or {"emails": [], "names": {}, "unresolved": [], "ambiguous": [], "dropped": []}
        notes = [f"Couldn't find \"{n}\" in the directory, so they aren't copied" for n in cc["unresolved"]]
        notes += [f"\"{a['name']}\" matches {', '.join(a['options'])}: add the right person below" for a in cc["ambiguous"]]
        if cc["dropped"]:
            notes.append(f"Only {LEAVE_MAX_CC} people can be copied: left out {', '.join(cc['dropped'])}")
        reason = (intent.get("reason") or "").strip()
        return {
            "id": action_id, "type": "create_leave", "tool": "create_leave_request", "title": "Leave request",
            "args": {"leave_type": lt["code"], "start_date": e["start_date"], "end_date": e["end_date"], "duration": intent.get("duration") or "FULL_DAY",
                     "half_day_session": intent.get("half_day_session") if intent.get("duration") == "HALF_DAY" else None,
                     "reason": reason, "cc_emails": cc["emails"]},
            "fields": fields, "options": options, "confirm_label": "Submit leave", "cancel_label": "Cancel",
            # The reason is LeaveDesk's required field; the card lets the user edit it and the CC list before submitting.
            "requires_comment": True, "comment_label": f"Reason (at least {LEAVE_REASON_MIN_LENGTH} characters)", "comment": reason,
            "min_comment": LEAVE_REASON_MIN_LENGTH, "cc": cc["emails"], "cc_names": cc["names"], "cc_notes": notes, "max_cc": LEAVE_MAX_CC,
        }
    r = obs["matches"]["matches"][0]
    label = r["leave_type"]["name"] if r.get("leave_type") else "Work from home"
    rng = describe_range(date.fromisoformat(str(r["start_date"])), date.fromisoformat(str(r["end_date"])))
    if t == "cancel_leave":
        return {
            "id": action_id, "type": "cancel_leave", "tool": "cancel_leave_request", "title": "Cancel leave request",
            "args": {"request_id": r["id"], "reason": intent.get("reason")},
            "fields": [{"label": "Request", "value": f"#{r['id']} {label}"}, {"label": "Dates", "value": rng},
                       {"label": "Days", "value": f"{r['total_days']:g}"}, {"label": "Status", "value": r["status"].title()}],
            "options": [], "confirm_label": "Cancel request", "cancel_label": "Keep it", "requires_comment": False,
            "comment_label": "Reason (optional)", "comment": intent.get("reason") or "", "target": {"start_date": str(r["start_date"]), "end_date": str(r["end_date"]), "total_days": r["total_days"], "leave_type": label},
        }
    decision = "approve" if t == "approve_request" else "reject"
    return {
        "id": action_id, "type": "decide_request", "tool": "decide_request", "title": f"{decision.title()} request",
        "args": {"kind": r.get("kind", "LEAVE"), "request_id": r["id"], "decision": decision, "comment": intent.get("reason")},
        "fields": [{"label": "Employee", "value": r["employee"]["full_name"]}, {"label": "Request", "value": f"#{r['id']} {label}"},
                   {"label": "Dates", "value": rng}, {"label": "Days", "value": f"{r['total_days']:g}"}],
        "options": [], "confirm_label": decision.title(), "cancel_label": "Not now",
        "requires_comment": decision == "reject", "comment_label": "Reason for rejection" if decision == "reject" else "Comment (optional)",
        "comment": intent.get("reason") or "",
        "target": {"employee": r["employee"]["full_name"], "leave_type": label, "range": rng},
    }
