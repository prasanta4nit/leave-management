"""Rule-based intent analysis (the offline brain, and the fallback when Claude is unavailable).

Produces the same intent structure as the Claude brain. Conversation memory (`slots` from the
previous turn and any pending clarification) is merged here, so follow-ups such as
"What about October 20 instead?" keep the earlier intent and leave type.
"""

from __future__ import annotations

import re
from datetime import date

from .context import AgentContext
from .dates import DateSpec, parse_dates

INTENTS = (
    "leave_balance", "holidays", "leave_eligibility", "apply_leave", "cancel_leave", "leave_history", "leave_requests",
    "policy_question", "team_calendar", "pending_approvals", "approve_request", "reject_request", "employee_lookup",
    "leave_report", "org_overview", "profile", "help", "unknown",
)
DATE_INTENTS = {"leave_eligibility", "apply_leave"}
ACTION_INTENTS = {"apply_leave", "cancel_leave", "approve_request", "reject_request"}

LEAVE_WORDS = {
    "casual": r"\bcasual\b|\bcl\b",
    "sick": r"\bsick\b|\bmedical leave\b|\bunwell\b|\bill\b",
    "annual": r"\bannual\b|\bearned leave\b|\bprivilege leave\b|\bvacation\b|\bpto\b|\bel\b|\bpl\b",
    "unpaid": r"\bunpaid\b|\bwithout pay\b|\blwp\b",
    "reserve": r"\breserve duty\b|\bmiluim\b|\breserve\b",
}
_LEAVEISH = r"(?:leaves?|days? off|time off|holidays?|vacation|pto|off)"

_I = re.I
# (intent, pattern, flags) - first match wins, so order encodes precedence.
PATTERNS: list[tuple[str, str, int]] = [
    ("help", r"^\s*(hi|hello|hey|help|good (morning|afternoon|evening))\b[\s!.?]*$|\bwhat can you do\b|\bhow can you help\b", _I),
    # Questions *about* a process are policy questions, not actions.
    ("policy_question", r"\b(can|could|how)\s+(i|do i|does one|one|we)\s+(cancel|modify|change|withdraw)\b|\bwho (can |will |should )?approves?\b|\bapproval (workflow|process|flow)\b", _I),
    ("reject_request", r"\b(reject|decline|deny)\b", _I),
    ("approve_request", r"^\s*(please\s+|can you\s+|could you\s+)?approve\b|\bapprove\s+(the|this|that|his|her|their)\s+(leave|request|wfh)\b|\bapprove\s+(leave\s+|request\s+)?#?\d+", _I),
    ("approve_request", r"\bapprove\s+[A-Z][a-z]+(?:'s|’s)?\b", 0),
    ("cancel_leave", r"\b(cancel|withdraw|revoke|retract|take back)\b", _I),
    # "Is my (sick) leave approved?" - but "Is my manager on leave?" asks about someone else.
    ("team_calendar", r"\b(is|are)\s+(?:my\s+)?(?:manager|boss|lead|colleague|teammates?|team|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)\s+(?:on leave|off|away|out|working from home)\b", _I),
    ("leave_requests", r"\b(is|are|was|has|have)\s+my\s+(?:\w+\s+)?(leave|request|application)s?\b|\bstatus of my\b", _I),
    ("pending_approvals", r"\b(pending|awaiting|waiting)\b[^.?!]*\b(approval|approve|decision|for me)\b|\bto approve\b|\bapprovals?\b|\bneeds? my (approval|decision)\b", _I),
    ("leave_report", r"\b(report|utili[sz]ation)\b", _I),
    ("org_overview", r"\b(organi[sz]ation|company[- ]wide|org[- ]wide|headcount|whole company|entire company|across the company)\b", _I),
    ("policy_question", r"\b(polic(y|ies)|carry[\s-]*(forward|over)|carried forward|roll[\s-]*over|encash\w*|maternity|paternity|parental|entitle\w*|rules?|notice period|lapse\w*|per year|each year|every year|annually|allowed to|am i allowed|reserve duty|miluim|work from home|wfh|optional holiday)", _I),
    ("holidays", r"\bholidays?\b|\bbank holiday|\bpublic holiday", _I),
    # "Can I ..." is a question even when it mentions applying.
    ("leave_eligibility", r"^\s*(can|could|may|should)\s+i\b|^\s*am i able\b|^\s*is it (ok|fine|possible)\b|^\s*would it be (ok|possible)\b", _I),
    ("apply_leave", rf"\b(apply|book|submit|file|put in|raise|log)\b[^.?!]*\b{_LEAVEISH}|\b(want|like|need|plan(?:ning)?|going|wish)\s+to\s+(take|go on|have|apply)\b"
                    rf"|\b(need|want|would like|i'd like)\b[^.?!]*\b(leave|day off|days off|time off)\b|^\s*(please\s+)?(take|book)\b", _I),
    ("leave_eligibility", r"\b(can|could|may|should) i\b[^.?!]*\b(take|get|go on|apply|have|be off)\b|\b(eligible|possible|feasible)\b|\bcheck (if|whether)\b", _I),
    ("leave_history", r"\b(history|have i taken|did i take|i took|taken so far|used so far|past leaves?|leaves? i (?:have )?(?:taken|used))\b", _I),
    ("leave_requests", r"\b(my (leave )?requests?|my pending|upcoming leaves?|my upcoming|applied leaves?|requests? i (?:have )?(?:made|submitted|applied))\b", _I),
    ("leave_balance", rf"\b(balance|how many|remaining|left|available|do i have)\b[^.?!]*\b{_LEAVEISH}|\b{_LEAVEISH}\b[^.?!]*\b(balance|remaining|left|available|do i have)\b|\bbalances?\b", _I),
    ("team_calendar", r"\bteam\b|\bteammates?\b|\bcolleagues?\b|\bwho(?:'s| is| are)?\s+(?:else\s+)?(?:off|out|away|on leave|absent|working from home)\b|\bconflicts?\b|\boverlap\w*\b", _I),
    ("profile", r"\bmy (profile|manager|department|details|designation)\b|\bwho is my manager\b|\bwho do i report to\b", _I),
    ("employee_lookup", r"\b(who is|look up|lookup|find|search for|contact details|email of|phone number of)\b", _I),
]
# How a new request or question starts (used to tell it apart from the answer to an open question).
NEW_REQUEST = re.compile(
    r"^\s*(please\s+)?(?:apply|book|submit|file|raise|cancel|withdraw|approve|reject|decline|show|list|check|give|tell|find|search|"
    r"what|how|who|when|where|which|why|(?:can|could|may|should)\s+(?:i|you|we)|is\s+(?:it|there|my)|are\s+there|do\s+i|does)\b",
    re.I,
)
FOLLOWUP = re.compile(r"^\s*(and\s+)?(what|how)\s+about\b|\binstead\b|^\s*(and|also)\b|\bsame (for|with)\b|\bwhat if\b|^\s*(then|ok(ay)?,?)\s", re.I)
_NAME_STOP = {
    "I", "My", "Me", "Can", "Could", "What", "When", "Who", "How", "Is", "Are", "Please", "Show", "Approve", "Reject", "Cancel",
    "The", "Leave", "Casual", "Sick", "Annual", "Unpaid", "Reserve", "Holiday", "Holidays", "Team", "Hi", "Hello", "Yes", "No",
    "And", "Also", "Find", "Look", "Search", "Tell", "Give", "List", "Check", "Do", "Does", "Did", "Will", "Would", "Should",
    "Today", "Tomorrow", "Next", "This", "Policy", "WFH", "PTO", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
    "November", "December", "Jan", "Feb", "Mar", "Apr", "Jun", "Jul", "Aug", "Sep", "Sept", "Oct", "Nov", "Dec", "Diwali",
    "Dussehra", "India", "Israel", "Ukraine", "HR", "Admin", "LeaveDesk", "Leaves", "Request", "Requests",
}


def classify(text: str) -> str | None:
    for intent, pattern, flags in PATTERNS:
        if re.search(pattern, text, flags):
            return intent
    return None


def leave_type_of(text: str) -> str | None:
    for word, pattern in LEAVE_WORDS.items():
        if re.search(pattern, text, re.I):
            return word
    return None


def employee_of(text: str) -> str | None:
    """A named colleague: "Pooja's balance", "leave of Rohan Das", "approve Sneha's request"."""
    name = r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)"
    for pattern in (rf"\b{name}'s\b", rf"\b{name}’s\b", rf"\b(?:for|of|about|approve|reject|decline)\s+{name}\b", rf"\bis\s+{name}\s+(?:on|off|away|out|in)\b",
                    rf"\bwho is\s+{name}\b", rf"\b(?:find|look up|search for)\s+{name}\b"):
        for m in re.finditer(pattern, text):
            parts = [p for p in m.group(1).split() if p not in _NAME_STOP]
            if parts:
                return " ".join(parts)
    return None


def request_id_of(text: str) -> int | None:
    m = re.search(r"#\s*(\d+)|\brequest\s*(?:no\.?|number|id)?\s*#?\s*(\d+)\b|\bid\s*(\d+)\b", text, re.I)
    return int(next(g for g in m.groups() if g)) if m else None


EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CC_CLAUSES = (
    # "cc Priya and Neha", "cc: priya@acme.example", "loop in Vikram"
    # (a "." counts as a sentence end only when a space or the end follows, so emails stay whole)
    re.compile(r",?\s*\b(?:please\s+)?(?:cc|c\.c\.|loop in)\b[:\s]+(?P<who>(?:[^.?!]|\.(?=\S))+?)(?=\s+(?:on|in)\s+(?:this|it|the\s+request|cc)\b|[.?!](?:\s|$)|\?|!|$)", re.I),
    # "keep Priya in CC", "add neha@acme.example in cc", "copy Vikram on it"
    re.compile(r",?\s*\b(?:and\s+)?(?:please\s+)?(?:keep|put|add|include|copy)\s+(?P<who>(?:[^.?!]|\.(?=\S))+?)\s+(?:in|on)\s+(?:the\s+)?(?:cc|copy|loop|it|this)\b", re.I),
    re.compile(r",?\s*\b(?:and\s+)?copy\s+(?P<who>[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?:\s*(?:,|and)\s*[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})*)", re.I),
)
_NOT_A_NAME = {"me", "myself", "him", "her", "them", "everyone", "everybody", "all", "please", "also", "too"}


def cc_of(text: str, ctx: AgentContext | None = None) -> tuple[list[str], str]:
    """People to copy on a leave application, and the text with those clauses removed (so they
    don't end up in the reason). Items are email addresses or names; names are looked up later."""
    items: list[str] = []
    rest = text
    for pattern in _CC_CLAUSES:
        for m in list(pattern.finditer(rest)):
            for part in re.split(r"\s*(?:,|;|&|\band\b)\s*", m.group("who"), flags=re.I):
                part = part.strip(" '\"")
                emails = EMAIL.findall(part)
                if emails:
                    items += [e.lower() for e in emails]
                    continue
                words = [w for w in re.findall(r"[A-Za-z][A-Za-z'.-]*", part) if w.lower() not in _NOT_A_NAME]
                if re.fullmatch(r"(?i)my\s+(manager|boss|lead)", part) and ctx and ctx.manager_name:
                    items.append(ctx.manager_name)
                elif words and len(words) <= 3 and words[0].lower() != "my":
                    items.append(" ".join(words))
        rest = pattern.sub("", rest)
    seen: list[str] = []
    for i in items:
        if i.lower() not in [s.lower() for s in seen]:
            seen.append(i)
    return seen, rest.strip()


def reason_of(text: str) -> str | None:
    m = re.search(r"\b(?:because(?: of)?|since|due to|reason(?:\s+is)?[:\s]+|as i (?:have|need|am|will))\s*(.+?)\s*[.?!]*$", text, re.I)
    if m:
        return m.group(1).strip()[:300] or None
    m = re.search(r"\bfor (?:my |a |an |the )?((?:sister'?s?|brother'?s?|friend'?s?|family|cousin'?s?)?\s*(?:wedding|trip|vacation|holiday|surgery|appointment|exam|move|moving|function|festival|event)\b.*?)\s*[.?!]*$", text, re.I)
    return m.group(1).strip()[:300] if m else None


def session_of(text: str) -> tuple[str, str | None]:
    t = text.lower()
    session = None
    if re.search(r"\b(first|1st) half\b|\bmorning\b", t):
        session = "FIRST_HALF"
    elif re.search(r"\b(second|2nd) half\b|\bafternoon\b", t):
        session = "SECOND_HALF"
    if re.search(r"\bhalf[\s-]?day\b", t) or session:
        return "HALF_DAY", session or "FIRST_HALF"
    return "FULL_DAY", None


def status_of(text: str) -> str | None:
    m = re.search(r"\b(pending|approved|rejected|cancell?ed)\b", text, re.I)
    return {"cancelled": "CANCELLED", "canceled": "CANCELLED"}.get(m.group(1).lower(), m.group(1).upper()) if m else None


def _empty_intent(text: str) -> dict:
    return {
        "type": "unknown", "leave_type": None, "start_date": None, "end_date": None, "window": None, "duration": "FULL_DAY",
        "half_day_session": None, "request_id": None, "employee": None, "query": text.strip(), "reason": None, "status": None,
        "year": None, "scope": None, "followup": False, "needs": [], "clarification": None, "source": "rules", "cc": [],
    }


def _apply_dates(intent: dict, spec: DateSpec) -> None:
    if spec.concrete:
        intent["start_date"], intent["end_date"], intent["window"] = spec.start.isoformat(), spec.end.isoformat(), None
    elif spec.kind == "window":
        intent["window"] = spec.as_dict()
        intent["start_date"] = intent["end_date"] = None


def analyze(text: str, ctx: AgentContext, memory: dict) -> dict:
    today = ctx.today
    slots = memory.get("slots") or {}
    pending = memory.get("pending_clarification")
    intent = _empty_intent(text)
    detected = classify(text)

    prefer = "past" if detected in ("leave_history",) else "future"
    window = None
    if pending and pending.get("window"):
        window = (date.fromisoformat(pending["window"]["start"]), date.fromisoformat(pending["window"]["end"]))
    spec = parse_dates(text, today, window=window, prefer=prefer)
    duration, session = session_of(text)
    leave_type = leave_type_of(text)
    request_id = request_id_of(text)
    employee = employee_of(text)
    if employee and employee.split()[0].lower() == ctx.first_name.lower():
        employee = None

    cc, without_cc = cc_of(text, ctx)

    # ---- answering a clarification question ---------------------------------
    missing = (pending or {}).get("missing")
    if pending and re.match(r"\s*(never ?mind|forget it|forget about it|cancel that|stop)\b", text, re.I):
        dropped = _empty_intent(text)
        dropped["dropped"] = True  # backing out of the open question
        return dropped
    # A reason is a statement, often mentioning holidays or trips ("Holiday in Goa with family"), so
    # intent keywords alone can't tell it apart. A new request or question starts like one
    # ("apply sick leave", "can I ...", "what ...") or ends with "?"; a bare leave type ("sick leave")
    # changes the type of the request being discussed.
    new_request = bool(NEW_REQUEST.match(text) or re.search(r"\?\s*$", text))
    type_only = bool(leave_type) and len(re.findall(r"[A-Za-z]+", text)) <= 3 and not new_request
    answers_reason = missing == "reason" and not new_request and not type_only
    if pending and missing == "reason" and type_only:
        merged = {**pending["intent"], "leave_type": leave_type, "clarification": None, "followup": True}
        return merged  # re-checked for the new type; the reason is asked for again
    if pending and (answers_reason or (missing != "reason" and (
            detected is None or detected == pending["intent"]["type"] or spec.concrete or request_id))):
        merged = dict(pending["intent"])
        merged["clarification"] = None
        merged["followup"] = True
        merged["cc"] = list(dict.fromkeys([*(merged.get("cc") or []), *cc]))
        if missing == "reason":
            merged["reason"] = without_cc[:1000] or merged.get("reason")  # the user's own words, verbatim
            merged["answered"] = "reason"
            return merged
        if missing == "dates" and (spec.concrete or spec.kind == "window"):
            _apply_dates(merged, spec)
        elif missing == "choice":
            merged["request_id"] = request_id or merged.get("request_id")
            if spec.concrete:
                _apply_dates(merged, spec)
            merged["employee"] = employee or merged.get("employee")
            if not (request_id or spec.concrete or employee):
                merged["query"] = text.strip()
        elif missing == "employee":
            merged["employee"] = employee or text.strip()
        merged["leave_type"] = leave_type or merged.get("leave_type")
        if duration == "HALF_DAY":
            merged["duration"], merged["half_day_session"] = duration, session
        merged["reason"] = merged.get("reason") or reason_of(without_cc)
        return merged

    # ---- follow-up to the previous turn -----------------------------------
    last = slots.get("intent")
    followup = bool(FOLLOWUP.search(text)) or (detected is None and bool(last) and (spec.kind != "none" or leave_type))
    if detected is None and followup and last:
        intent.update({k: last.get(k) for k in ("type", "leave_type", "start_date", "end_date", "window", "duration", "half_day_session", "employee", "scope")})
        intent["followup"] = True
        if last.get("type") in ("approve_request", "reject_request", "cancel_leave"):
            intent["type"] = "leave_eligibility"  # never re-run a write action implicitly
    else:
        intent["type"] = detected or "unknown"

    t = intent["type"]
    if spec.kind != "none":
        _apply_dates(intent, spec)
    if leave_type:
        intent["leave_type"] = leave_type
    if duration == "HALF_DAY":
        intent["duration"], intent["half_day_session"] = duration, session
    intent["request_id"] = request_id
    if employee:
        intent["employee"] = employee
    intent["reason"] = reason_of(without_cc)
    intent["cc"] = cc
    intent["status"] = status_of(text)
    if spec.kind == "window" and spec.label and spec.label.isdigit():
        intent["year"] = int(spec.label)
    elif re.search(r"\blast year\b", text, re.I):
        intent["year"] = today.year - 1
    if re.search(r"\b(company|everyone|whole company|all employees)\b", text, re.I):
        intent["scope"] = "company"
    elif re.search(r"\bdepartment\b", text, re.I):
        intent["scope"] = "department"
    intent["followup"] = followup

    # Questions about another person's leave go to their balance/history, not the user's.
    if t == "unknown" and employee and re.search(r"\bleaves?\b|\bbalance\b", text, re.I):
        intent["type"] = "leave_balance"
    if t == "employee_lookup" and not employee:
        intent["employee"] = re.sub(r"^.*\b(who is|look up|lookup|find|search for)\s+", "", text, flags=re.I).strip(" ?.")
    if t == "team_calendar" and ctx.is_hr and re.search(r"\btoday\b", text, re.I) and not intent["scope"]:
        intent["scope"] = "company"
    # "apply sick leave" while a leave request is still being discussed: same dates, new details.
    prev = (pending or {}).get("intent") or {}
    if (intent["type"] in DATE_INTENTS and prev.get("type") in DATE_INTENTS and prev.get("start_date")
            and not intent["start_date"] and not intent["window"]):
        intent["start_date"], intent["end_date"] = prev["start_date"], prev["end_date"]
        intent["duration"], intent["half_day_session"] = prev.get("duration", "FULL_DAY"), prev.get("half_day_session")
        intent["cc"] = intent["cc"] or prev.get("cc") or []
        intent["followup"] = True
    return intent


def describe(intent: dict) -> str:
    """Short, human-readable intent summary for the trace."""
    label = intent["type"].replace("_", " ").capitalize()
    bits = [label]
    if intent.get("leave_type"):
        bits.append(intent["leave_type"])
    if intent.get("start_date"):
        s, e = intent["start_date"], intent["end_date"]
        bits.append(s if s == e else f"{s} → {e}")
    elif intent.get("window"):
        bits.append(intent["window"]["label"] or "vague dates")
    if intent.get("employee"):
        bits.append(f"about {intent['employee']}")
    if intent.get("request_id"):
        bits.append(f"#{intent['request_id']}")
    if intent.get("followup"):
        bits.append("follow-up")
    return " · ".join(bits)
