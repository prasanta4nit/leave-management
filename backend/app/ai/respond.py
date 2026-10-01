"""Answers built from tool results: the rule brain's wording, and the UI cards for both brains.

Every number and policy statement here comes from a tool result or a retrieved policy section.
When a fact could not be verified (a tool failed), the answer says so instead of estimating.
"""

from __future__ import annotations

import re
from datetime import date

from .context import AgentContext
from .dates import describe_range
from .planning import result_for


def _d(value: str) -> str:
    return date.fromisoformat(str(value)).strftime("%a %d %b")


def _days(n) -> str:
    if n is None:
        return "no fixed quota"
    return f"{n:g} day{'s' if n != 1 else ''}"


def _span(start: str, end: str) -> str:
    return _d(start) if str(start) == str(end) else f"{_d(start)}–{_d(end)}"


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


_PRIVATE = {"get_leave_balance", "get_leave_history", "get_employee_profile"}


def _failure_text(f: dict, intent: dict | None = None) -> str:
    who = (intent or {}).get("employee")
    what = f"{who}'s {f['label'].lower()}" if who else f"the {f['label'].lower()}"
    if f["kind"] == "forbidden":
        if f["tool"] in _PRIVATE:
            return (f"LeaveDesk didn't allow me to view {what}. Leave balances and history are visible only to the employee, "
                    "their management chain and HR.")
        if f["tool"] in ("get_org_overview",):
            return "The organization overview is available to HR and Admins only, and LeaveDesk didn't allow me to open it for you."
        return f"LeaveDesk didn't allow me to access {what} ({f['message'].removeprefix('Access denied by LeaveDesk: ')})."
    if f["kind"] == "unavailable":
        return f"I couldn't reach LeaveDesk for {what}, even after retrying, so I can't verify it right now. Please try again in a few minutes."
    if f["kind"] == "not_found":
        return f"{f['message']}."
    return f["message"]


def _first_sentences(text: str, n: int = 2) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[:n])


def citations_text(sources: list[dict], limit: int = 2) -> str:
    return "; ".join(f"{s['doc_title']} §{s['section'] or s['heading']}" for s in sources[:limit])


# ---- cards ----------------------------------------------------------------------

def cards_for(state: dict) -> list[dict]:
    intent, results, obs = state["intent"], state.get("results") or [], state.get("observations") or {}
    t = intent["type"]
    cards: list[dict] = []
    if t in ("leave_eligibility", "apply_leave") and obs.get("eligibility") and obs["eligibility"].get("status") != "unverified":
        e = obs["eligibility"]
        cards.append({"type": "eligibility", **{k: e.get(k) for k in (
            "status", "range", "start_date", "end_date", "calendar_days", "working_days", "weekends", "holidays", "off_days", "available",
            "balance_after", "leave_type", "reason", "conflicts", "team_checked", "candidates")}})
    bal = result_for(results, "get_leave_balance")
    if bal and bal["ok"] and t in ("leave_balance",):
        cards.append({"type": "balances", "year": bal["data"]["year"], "employee": bal["data"]["employee"],
                      "rows": [{k: r[k] for k in ("leave_type_name", "leave_type_code", "color", "is_unlimited", "credited", "used", "pending", "available")}
                               for r in bal["data"]["balances"]]})
    hol = result_for(results, "get_holidays")
    if hol and hol["ok"] and t == "holidays":
        cards.append({"type": "holidays", "calendar": hol["data"]["calendar"], "start": hol["data"]["start"], "end": hol["data"]["end"],
                      "rows": [{k: h.get(k) for k in ("date", "weekday", "name", "is_optional", "opted_in")} for h in hol["data"]["holidays"]]})
    for tool, kind in (("get_leave_history", "history"), ("get_leave_requests", "requests"), ("get_pending_approvals", "approvals")):
        r = result_for(results, tool)
        if r and r["ok"] and t in ("leave_history", "leave_requests", "pending_approvals"):
            cards.append({"type": "requests", "title": kind, "rows": [_row(x) for x in r["data"]["requests"][:15]]})
    return cards


def _row(r: dict) -> dict:
    return {"id": r["id"], "kind": r.get("kind", "LEAVE"), "employee": r["employee"]["full_name"], "leave_type": (r.get("leave_type") or {}).get("name", "WFH"),
            "color": (r.get("leave_type") or {}).get("color"), "start_date": str(r["start_date"]), "end_date": str(r["end_date"]),
            "total_days": r["total_days"], "status": r["status"]}


# ---- answers ----------------------------------------------------------------------

def suggestions_for(intent: dict, ctx: AgentContext) -> list[str]:
    t = intent["type"]
    if t == "leave_balance":
        return ["Can I take leave next Friday?", "What are the holidays next month?"]
    if t == "holidays":
        return ["Can I take leave around the next holiday?", "What is the holiday policy?"]
    if t == "leave_eligibility":
        return ["Apply for it", "What about the week after?"]
    if t == "policy_question":
        return ["How many casual leaves do I have?", "What is the sick leave policy?"]
    if t in ("help", "unknown"):
        base = ["How many leaves do I have?", "What are the holidays next month?", "Can I carry forward my leave?", "I want to take leave next week"]
        if ctx.is_manager or ctx.is_hr:
            base.insert(1, "Show pending approvals")
        return base[:4]
    return []


def compose(state: dict, ctx: AgentContext) -> str:
    """The rule brain's answer for a completed (non-action) turn."""
    intent, results, obs = state["intent"], state.get("results") or [], state.get("observations") or {}
    t = intent["type"]
    failures = obs.get("failures") or []

    if t == "help":
        return help_text(ctx)
    if t == "unknown":
        if intent.get("dropped"):
            return "OK, I've dropped that. Nothing was submitted. What would you like to do next?"
        if obs.get("sources"):
            return policy_text(intent, results, obs)
        searched = any(r["tool"] == "get_leave_policy" for r in results)
        return (("I couldn't find anything about that in LeaveDesk or the HR policy documents available to me, so I'd rather not guess. "
                 "HR can help with it. " if searched else "")
                + "I can check your leave balance, holidays, team calendar and HR policies, work out whether you can take particular "
                "dates, and submit or cancel leave for you (after you confirm). What would you like to do?")

    if t == "leave_balance":
        r = result_for(results, "get_leave_balance")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't verify your leave balance right now."
        d = r["data"]
        who = "You have" if d["employee"] == "me" else f"{d['employee']['full_name']} has"
        rows = d["balances"]
        if len(rows) == 1 and not rows[0]["is_unlimited"]:
            b = rows[0]
            extra = f" ({b['credited']:g} credited, {b['used']:g} used" + (f", {b['pending']:g} pending approval" if b["pending"] else "") + ")"
            return f"{who} **{_days(b['available'])}** of {b['leave_type_name']} available for {d['year']}{extra}."
        lines = [f"{who} these leave balances for {d['year']}:"]
        for b in rows:
            if b["is_unlimited"]:
                lines.append(f"- **{b['leave_type_name']}** — no fixed quota" + (f" ({b['used']:g} used)" if b["used"] else ""))
            else:
                lines.append(f"- **{b['leave_type_name']}** — {b['available']:g} available ({b['credited']:g} credited, {b['used']:g} used"
                             + (f", {b['pending']:g} pending" if b["pending"] else "") + ")")
        return "\n".join(lines)

    if t == "holidays":
        r = result_for(results, "get_holidays")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load your holiday calendar."
        d = r["data"]
        span = describe_range(date.fromisoformat(d["start"]), date.fromisoformat(d["end"]))
        if not d["holidays"]:
            return f"There are no holidays in your {d['calendar']} calendar for {span}."
        lines = [f"Holidays in your **{d['calendar']}** calendar ({span}):"]
        for h in d["holidays"]:
            opt = " — optional" + (" (you've opted in)" if h.get("opted_in") else "") if h["is_optional"] else ""
            lines.append(f"- {_d(h['date'])} — {h['name']}{opt}")
        return "\n".join(lines)

    if t in ("leave_eligibility", "apply_leave"):
        return eligibility_text(obs.get("eligibility"), obs, failures, confirm=False)

    if t == "policy_question":
        if not obs.get("sources"):
            if any(f["tool"] == "get_leave_policy" for f in failures):
                return "I couldn't search the HR policy documents just now, so I can't answer that reliably. Please try again shortly."
            return ("I couldn't find anything about that in the HR policy documents available to me, so I'd rather not guess. "
                    "Please check with HR.")
        return policy_text(intent, results, obs)

    if t in ("leave_history", "leave_requests"):
        tool = "get_leave_history" if t == "leave_history" else "get_leave_requests"
        r = result_for(results, tool)
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load those requests."
        rows = r["data"]["requests"]
        if not rows:
            return "There are no leave requests matching that."
        lines = [f"Found {len(rows)} leave request{'s' if len(rows) != 1 else ''}:"]
        for x in rows[:10]:
            who = "" if t == "leave_history" and r["data"].get("employee") == "me" else f"{x['employee']['full_name']} — "
            lines.append(f"- #{x['id']} {who}{x['leave_type']['name']}, {describe_range(date.fromisoformat(str(x['start_date'])), date.fromisoformat(str(x['end_date'])))} "
                         f"({_days(x['total_days'])}) — **{x['status'].title()}**")
        if len(rows) > 10:
            lines.append(f"…and {len(rows) - 10} more.")
        return "\n".join(lines)

    if t == "team_calendar":
        r = result_for(results, "get_team_calendar")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load the team calendar."
        d = r["data"]
        span = describe_range(date.fromisoformat(str(d["start"])), date.fromisoformat(str(d["end"])))
        others = [x for x in d["leaves"] if x["employee"]["id"] != d["me_id"]]
        wfh = [x for x in d["wfh"] if x["employee"]["id"] != d["me_id"]]
        if not others and not wfh:
            return f"Nobody in your {intent.get('scope') or 'team'} is on leave or working from home for {span} ({d['members']} people)."
        lines = [f"Away between {span}:"]
        for x in sorted(others, key=lambda x: str(x["start_date"])):
            lines.append(f"- **{x['employee']['full_name']}** — {x['leave_type']['name']}, {describe_range(date.fromisoformat(str(x['start_date'])), date.fromisoformat(str(x['end_date'])))}"
                         + (" (pending)" if x["status"] == "PENDING" else ""))
        for x in wfh:
            lines.append(f"- **{x['employee']['full_name']}** — working from home, {describe_range(date.fromisoformat(str(x['start_date'])), date.fromisoformat(str(x['end_date'])))}")
        return "\n".join(lines)

    if t in ("pending_approvals", "approve_request", "reject_request"):
        r = result_for(results, "get_pending_approvals")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load pending approvals."
        mine = [x for x in r["data"]["requests"] if x.get("awaiting_me") or x.get("can_override")]
        if t != "pending_approvals":
            m = obs.get("matches") or {}
            if m.get("not_actionable"):
                return f"Request #{intent['request_id']} isn't waiting for your decision, so I can't {t.split('_')[0]} it."
            if not mine:
                return "There are no requests waiting for your approval, so there is nothing for me to approve or reject."
            return "I couldn't find a pending request matching that. " + ("Requests waiting for you: " + "; ".join(
                f"#{x['id']} {x['employee']['full_name']}" for x in mine[:5]) + "." if mine else "")
        if not mine:
            return "Nothing is waiting for your approval right now."
        lines = [f"{len(mine)} request{'s' if len(mine) != 1 else ''} waiting for your decision:"]
        for x in mine[:10]:
            what = x["leave_type"]["name"] if x.get("leave_type") else "Work from home"
            flag = " — HR override" if x.get("can_override") and not x.get("awaiting_me") else ""
            lines.append(f"- #{x['id']} **{x['employee']['full_name']}** — {what}, {describe_range(date.fromisoformat(str(x['start_date'])), date.fromisoformat(str(x['end_date'])))} "
                         f"({_days(x['total_days'])}){flag}")
        return "\n".join(lines)

    if t == "cancel_leave":
        m = obs.get("matches") or {}
        if not m.get("loaded"):
            return _failure_text(failures[0], intent) if failures else "I couldn't load your leave requests."
        if m.get("not_actionable"):
            return f"Request #{intent['request_id']} can't be cancelled from here — it's not pending or upcoming."
        if not m["pool"]:
            return "You don't have any pending or upcoming approved leave to cancel."
        return "I couldn't find an upcoming leave request matching that. Tell me the dates or request number you'd like to cancel."

    if t == "employee_lookup":
        r = result_for(results, "search_employees")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't search the directory."
        rows = r["data"]["employees"]
        if not rows:
            return f"I couldn't find anyone matching '{r['data']['query']}' in the directory."
        return "\n".join([f"Directory results for '{r['data']['query']}':"] + [
            f"- **{e['full_name']}** — {e.get('designation') or '—'}, {e.get('department') or '—'} ({e.get('country_code') or '—'})"
            + (f", reports to {e['manager']['full_name']}" if e.get("manager") else "") for e in rows[:8]])

    if t == "profile":
        r = result_for(results, "get_employee_profile")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load the profile."
        p = r["data"]
        return (f"**{p['full_name']}** — {p.get('designation') or '—'}, {p.get('department') or '—'}. "
                f"Country: {p.get('country_code') or '—'}" + (f", holiday calendar: {p['holiday_calendar']['name']}" if p.get("holiday_calendar") else "")
                + (f". Reports to **{p['manager']['full_name']}**." if p.get("manager") else "."))

    if t == "leave_report":
        r = result_for(results, "get_leave_report")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load the report."
        from .tools import _report_compact

        c = _report_compact(r["data"])
        lines = [f"Leave utilization covering {c['employees']} people:"]
        for name, v in c["by_leave_type"].items():
            if v["credited"]:
                lines.append(f"- **{name}** — {v['used']:g} of {v['credited']:g} days used ({v['used'] / v['credited'] * 100:.0f}%), {v['pending']:g} pending")
        return "\n".join(lines)

    if t == "org_overview":
        r = result_for(results, "get_org_overview")
        if not r or not r["ok"]:
            return _failure_text(failures[0], intent) if failures else "I couldn't load the organization overview."
        d = r["data"]
        away = ", ".join(p["full_name"] for p in d["on_leave_today"]) or "nobody"
        return (f"**{d['headcount']}** active employees in {d['departments']} departments. On leave today: {away}. "
                f"Working from home: {len(d['wfh_today'])}. Pending requests: {d['pending']['leave']} leave, {d['pending']['wfh']} WFH.")

    return "Here's what I found." if not failures else _failure_text(failures[0], intent)


def _cite(s: dict) -> str:
    return f"§{s['section'] or s['heading']}"


def policy_text(intent: dict, results: list[dict], obs: dict) -> str:
    """Quote the best-matching policy section, plus a country-specific one when it adds something."""
    sources = obs["sources"]
    top = sources[0]
    text = f"According to the **{top['doc_title']}** ({_cite(top)} {top['heading']}): {_first_sentences(top['snippet'])}"
    extra = next((s for s in sources[1:4] if s["chunk_id"] != top["chunk_id"] and s["score"] >= top["score"] * 0.85
                  and _first_sentences(s["snippet"], 1) not in text), None)
    if extra:
        where = "also says" if extra["doc_id"] == top["doc_id"] else "adds"
        text += f"\n\nThe **{extra['doc_title']}** ({_cite(extra)} {extra['heading']}) {where}: {_first_sentences(extra['snippet'], 2)}"
    lt = result_for(results, "get_leave_types")
    if lt and lt["ok"]:
        types = lt["data"]["leave_types"]
        if intent.get("leave_type"):
            types = [x for x in types if intent["leave_type"] in (x["name"] + x["code"]).lower()]
        if re.search(r"carr|roll", intent.get("query") or "", re.I) and types:
            parts = [f"{x['name']} — " + (f"up to {x['max_carry_forward']:g} days" if x["carry_forward_enabled"] else "no carry forward")
                     for x in types if not x["is_unlimited"]]
            if parts:
                text += "\n\nYour leave types in LeaveDesk: " + "; ".join(parts) + "."
        elif len(types) == 1 and not types[0]["is_unlimited"]:
            x = types[0]
            text += f"\n\nIn LeaveDesk, your {x['name']} is set up with {x['annual_quota']:g} days per year" + (
                f" and carry forward up to {x['max_carry_forward']:g} days." if x["carry_forward_enabled"] else " and no carry forward.")
    return text


def help_text(ctx: AgentContext) -> str:
    lines = [f"Hi {ctx.first_name}! I'm your LeaveDesk HR assistant. I can:",
             "- check your **leave balances**, **holidays** and **leave history**",
             "- work out whether you can take particular dates (working days, holidays, team clashes)",
             "- answer **HR policy** questions, with the policy section as the source",
             "- **submit or cancel** leave for you — always after you confirm"]
    if ctx.is_manager or ctx.is_hr:
        lines.append("- show your **team calendar** and **pending approvals**, and approve or reject requests")
    if ctx.is_hr:
        lines.append("- give an **organization overview** and **utilization reports**")
    return "\n".join(lines)


def cc_label(emails: list[str], names: dict | None = None) -> str:
    names = names or {}
    return ", ".join(names.get(e, e) for e in emails)


def eligibility_text(e: dict | None, obs: dict, failures: list[dict], confirm: bool, action: dict | None = None) -> str:
    if not e:
        return "I need the dates you'd like to take off."
    if e["status"] == "unverified":
        return (f"I couldn't verify {e['range']} with LeaveDesk ({e.get('error')}), so I can't tell you whether it's possible. "
                "Please try again shortly.")
    lt = e["leave_type"]["name"]
    if e["status"] == "holiday_only":
        named = [h for h in e.get("holidays") or []]
        if named:
            what = ", ".join(f"{_d(h['date'])} is {h['name']}" for h in named)
            return f"No leave needed — {what}, a holiday in your calendar" + (", and the other days are weekend days." if len(e.get("off_days") or []) > len(named) else ".")
        return f"No leave needed — {e['range']} falls entirely on weekend days in your calendar."
    if e["status"] == "not_eligible":
        text = f"You can't take **{lt}** for {e['range']}: {e['reason']}."
        alts = e.get("alternatives") or []
        if alts:
            text += " You could use " + " or ".join(f"**{a['leave_type']['name']}** ({_days(a['total_days'])}, {a['balance_after']:g} left after)" if a.get("balance_after") is not None
                                                 else f"**{a['leave_type']['name']}**" for a in alts[:2]) + " instead."
        return text

    parts = []
    if confirm:
        parts.append(f"I checked **{e['range']}**.")
    else:
        parts.append(f"Yes — you can take **{lt}** for **{e['range']}**.")
    breakdown = [f"- Requested: {e['calendar_days']} day{'s' if e['calendar_days'] != 1 else ''}"]
    if e.get("weekends"):
        breakdown.append(f"- Weekend: {e['weekends']} day{'s' if e['weekends'] != 1 else ''} (not counted)")
    for h in e.get("holidays") or []:
        breakdown.append(f"- Holiday: {_d(h['date'])} — {h['name']} (not counted)")
    breakdown.append(f"- Working days: **{e['working_days']:g}**")
    if e.get("available") is not None:
        breakdown.append(f"- {lt} balance: {e['available']:g} available → {e['balance_after']:g} after")
    parts.append("\n".join(breakdown))
    others = [c for c in e.get("candidates") or [] if c["eligible"] and c["leave_type"]["code"] != e["leave_type"]["code"]]
    blocked = [c for c in e.get("candidates") or [] if not c["eligible"]]
    notes = []
    if not e.get("requested_type") and others:
        notes.append(f"{' and '.join(c['leave_type']['name'] for c in others[:2])} would also work.")
    if not e.get("requested_type") and blocked:
        notes.append(" ".join(f"{c['leave_type']['name']} isn't possible: {c['reason'].rstrip('.')}." for c in blocked[:2]))
    if e.get("team_checked"):
        if e.get("conflicts"):
            who = "; ".join(f"{c['employee']} ({c['leave_type']}, {_span(c['start_date'], c['end_date'])}{', pending' if c['status'] == 'PENDING' else ''})" for c in e["conflicts"][:3])
            notes.append(f"Heads-up: teammates away in that period — {who}.")
        else:
            notes.append("No one else on your team is away then.")
    elif any(f["tool"] == "get_team_calendar" for f in failures):
        notes.append("I couldn't check the team calendar for clashes.")
    sources = obs.get("sources") or []
    if sources:
        sentences = re.split(r"(?<=[.!?])\s+", sources[0]["snippet"].strip())
        rules = [s for s in sentences if re.search(r"notice|advance|consecutive|at most|at least", s, re.I)]
        kind = lt.split()[0].lower()  # "sick" in "Sick Leave": prefer the rule about this leave type
        rule = next((s for s in rules if kind in s.lower()), rules[0] if rules else sentences[0])
        notes.append(f"Policy: {rule} ({citations_text(sources, 1)})")
    if notes:
        parts.append(" ".join(notes))
    if confirm:
        if action:
            lines = [f"- Reason: \"{action['args']['reason']}\""]
            lines.append(f"- CC: {cc_label(action['cc'], action.get('cc_names'))}" if action.get("cc") else "- CC: nobody (you can add people on the card)")
            lines += [f"- Note: {n}" for n in action.get("cc_notes") or []]
            parts.append("\n".join(lines))
        article = _a(lt).split(" ", 1)[0]
        parts.append(f"Shall I submit {article} **{lt}** request?")
    return "\n\n".join(parts)


def confirm_text(state: dict, ctx: AgentContext) -> str:
    action, obs = state["pending_action"], state.get("observations") or {}
    if action["type"] == "create_leave":
        return eligibility_text(obs.get("eligibility"), obs, obs.get("failures") or [], confirm=True, action=action)
    t = action.get("target") or {}
    if action["type"] == "cancel_leave":
        return (f"I found your **{t['leave_type']}** request #{action['args']['request_id']} for {describe_range(date.fromisoformat(t['start_date']), date.fromisoformat(t['end_date']))} "
                f"({_days(t['total_days'])}). Shall I cancel it? The days will go back to your balance.")
    verb = action["args"]["decision"]
    text = f"Shall I **{verb}** {t['employee']}'s {t['leave_type']} request #{action['args']['request_id']} ({t['range']})?"
    if action["requires_comment"] and not action.get("comment"):
        text += " A reason is required for a rejection — add it below."
    return text


def result_text(state: dict, ctx: AgentContext) -> str:
    action, res, ver = state["pending_action"], state.get("action_result") or {}, state.get("verification") or {}
    if res.get("declined"):
        if res.get("error"):
            return f"I didn't go ahead: {res['error']}. Nothing was changed; ask me again when you're ready."
        return "OK — I haven't submitted anything." if action["type"] == "create_leave" else "OK — I've left it unchanged."
    if not res.get("ok"):
        if ver.get("found"):
            return f"The request went through after all — {ver['summary']}"
        return f"That didn't go through: {res.get('error', {}).get('message', 'unknown error')}. Nothing was changed."
    data = res["data"]
    check = " ✓ Verified in LeaveDesk." if ver.get("verified") else (" I couldn't re-check it afterwards — please confirm on the My leave page." if not ver.get("checked") else f" ⚠ {ver.get('summary')}")
    if action["type"] == "create_leave":
        rng = describe_range(date.fromisoformat(str(data["start_date"])), date.fromisoformat(str(data["end_date"])))
        if data["status"] == "APPROVED":
            status = "and it was **approved automatically**"
        else:
            who = (data.get("current_approver") or {}).get("full_name") or ("HR" if data.get("approval_stage") == "HR" else "your manager")
            status = f"and is **pending approval** from {who}"
        copied = f" {cc_label(data['cc_emails'], action.get('cc_names'))} will be copied on its emails." if data.get("cc_emails") else ""
        return f"Done — your **{data['leave_type']['name']}** request #{data['id']} for {rng} ({_days(data['total_days'])}) is submitted {status}.{copied}{check}"
    if action["type"] == "cancel_leave":
        return f"Cancelled request #{data['id']} — {_days(data['total_days'])} of {data['leave_type']['name']} are back in your balance.{check}"
    outcome = data["outcome"]
    req = data["request"]
    msg = {"APPROVED": "approved", "REJECTED": "rejected", "ESCALATED": "approved and sent to HR for final approval"}.get(outcome, outcome.lower())
    return f"Request #{req['id']} from {req['employee']['full_name']} is {msg}.{check}"
