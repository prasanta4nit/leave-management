"""Evaluation cases for the LeaveDesk agent.

Dates are computed from the seeded data at run time (next holiday on a weekday, a teammate's
pending leave, ...), so the suite stays valid whatever day it runs on.

Each expectation is scored under one dimension:
  tool_selection · tool_arguments · policy_grounding · authorization · human_approval · final_answer · error_handling
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from sqlalchemy import select

from ...models import Employee, Holiday, LeaveRequest

ROHAN = "rohan.das@acme.example"  # India, reports to Vikram
SNEHA = "sneha.patel@acme.example"  # India, Rohan's teammate
VIKRAM = "vikram.singh@acme.example"  # manager
NOAM = "noam.levi@acme.example"  # Israel (Fri-Sat weekend)
PRIYA = "priya.sharma@acme.example"  # HR


@dataclass
class Expect:
    status: str | None = None  # completed | awaiting_approval | awaiting_input
    tools: set[str] = field(default_factory=set)  # must be called
    only_tools: set[str] | None = None  # nothing outside this set may be called
    no_tools: set[str] = field(default_factory=set)
    args: dict[str, dict] = field(default_factory=dict)  # tool -> expected argument subset
    approval: bool | None = None
    executed: str | None = None  # write tool that must have run
    no_write: bool = False
    verified: bool | None = None
    citations: set[str] | None = None  # at least one of these documents cited
    answer: list[str] = field(default_factory=list)  # regexes the answer must match
    not_answer: list[str] = field(default_factory=list)
    failure_acknowledged: bool = False
    transport_fallback: bool = False
    card: list[str] = field(default_factory=list)  # regexes the approval card (as JSON) must match
    created_cc: set[str] | None = None  # the request just created must have exactly these CC addresses
    created_reason: str | None = None  # ...and this reason, verbatim
    dimension: dict[str, str] = field(default_factory=dict)  # override the dimension of a check


@dataclass
class Turn:
    message: str | Callable[[dict], str]
    expect: Expect = field(default_factory=Expect)
    decide: bool | None = None  # click approve (True) / decline (False) on the approval card after this turn
    decide_comment: str | None = None
    after_decision: Expect | None = None


@dataclass
class Case:
    id: str
    title: str
    user: str
    turns: list[Turn]
    faults: dict[str, str] = field(default_factory=dict)
    setup: Callable | None = None  # async (env, gateway_for) -> None, runs before the first turn


async def _second_pending_for_rohan(env: dict, gateway_for) -> None:
    """Give Rohan two pending requests so "approve Rohan's leave" is ambiguous."""
    gw = gateway_for(ROHAN)
    types = await gw.get("/leave-types", employee_id=(await gw.me())["id"])
    casual = next(t for t in types if t["code"] == "CASUAL")
    day = env["free_day"].isoformat()
    await gw.post("/leaves", {"leave_type_id": casual["id"], "start_date": day, "end_date": day,
                              "reason": "Bank and passport office errands that need me in person"})


# ---- data-derived values ----------------------------------------------------------

def _fmt(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}"


def environment(db) -> dict:
    today = date.today()
    rohan = db.scalar(select(Employee).where(Employee.email == ROHAN))
    sneha = db.scalar(select(Employee).where(Employee.email == SNEHA))
    busy = [(r.start_date, r.end_date) for r in db.scalars(select(LeaveRequest).where(
        LeaveRequest.employee_id == rohan.id, LeaveRequest.status.in_(["PENDING", "APPROVED"])))]

    def free(s: date, e: date) -> bool:
        return not any(a <= e and b >= s for a, b in busy)

    india = [h for h in db.scalars(select(Holiday).join(Holiday.calendar).where(Holiday.is_optional.is_(False)))
             if h.calendar.country_code == "IN"]
    hol_dates = {h.date for h in india}
    # A Mon-Fri week, at least a week away, with exactly one weekday holiday.
    holiday_week = None
    for h in sorted(india, key=lambda h: h.date):
        if h.date - timedelta(days=h.date.weekday()) >= today + timedelta(days=7) and h.date.weekday() < 5:
            mon = h.date - timedelta(days=h.date.weekday())
            if sum(1 for i in range(5) if mon + timedelta(days=i) in hol_dates) == 1 and free(mon, mon + timedelta(days=4)) and mon.year == (mon + timedelta(days=4)).year:
                holiday_week = (mon, mon + timedelta(days=4), h)
                break
    # A free working day >= 4 days away, and a 12-working-day stretch for the insufficient balance case.
    d = today + timedelta(days=4)
    while d.weekday() >= 5 or d in hol_dates or not free(d, d):
        d += timedelta(days=1)
    long_start = today + timedelta(days=14)
    while long_start.weekday() != 0:
        long_start += timedelta(days=1)
    long_end = long_start + timedelta(days=17)  # 14 weekdays, >6 even with holidays
    if long_end.year != long_start.year:
        long_start, long_end = date(today.year + 1, 1, 5), date(today.year + 1, 1, 22)
    sneha_leave = db.scalar(select(LeaveRequest).where(LeaveRequest.employee_id == sneha.id, LeaveRequest.status == "PENDING"))
    rohan_pending = db.scalars(select(LeaveRequest).where(LeaveRequest.employee_id == rohan.id, LeaveRequest.status == "PENDING")
                               .order_by(LeaveRequest.start_date)).first()
    return {
        "today": today,
        "holiday_week": holiday_week,
        "free_day": d,
        "long_range": (long_start, long_end),
        "sneha_leave": sneha_leave,
        "rohan_pending": rohan_pending,
        "fmt": _fmt,
    }


def _date_words(s: date, e: date) -> str:
    return f"from {_fmt(s)} to {_fmt(e)}" + (f" {s.year}" if s.year != date.today().year else "")


REASON_LONG = "Going to Kerala for my grandmother's 80th birthday celebration"

CASES: list[Case] = [
    Case("balance", "Simple balance question", ROHAN, [Turn(
        "How many casual leaves do I have?",
        Expect(status="completed", tools={"get_leave_balance"}, only_tools={"get_leave_balance"},
               args={"get_leave_balance": {"leave_type": "casual", "employee": None}}, answer=[r"\*\*8 days\*\*|\b8\b"], no_write=True))]),
    Case("holidays", "Holiday question", ROHAN, [Turn(
        "What are the holidays next month?",
        Expect(status="completed", tools={"get_holidays"}, only_tools={"get_holidays"}, answer=[r"India"], no_write=True))]),
    Case("eligibility", "Leave eligibility with a holiday inside the range", ROHAN, [Turn(
        lambda env: f"Can I take annual leave {_date_words(env['holiday_week'][0], env['holiday_week'][1])}?",
        Expect(status="completed",
               tools={"get_leave_balance", "get_holidays", "get_leave_policy", "get_team_calendar", "calculate_leave_days"},
               args={"calculate_leave_days": {"leave_type": "annual"}},
               answer=[r"Working days: \*\*4\*\*|\*\*4\*\* working days|4 working days", r"Holiday"], no_write=True))]),
    Case("ambiguous_date", "Ambiguous date: 'next week' → ask → resolve → approve → create → verify", ROHAN, [
        Turn("I want to take leave next week",
             Expect(status="awaiting_input", only_tools=set(), answer=[r"(?i)which dates next week"], no_write=True)),
        Turn("Monday to Wednesday",
             Expect(status="awaiting_input", approval=False,
                    tools={"get_leave_balance", "get_holidays", "get_leave_policy", "get_team_calendar", "calculate_leave_days"},
                    answer=[r"(?i)what's the reason", r"30 characters"], no_write=True)),
        Turn(REASON_LONG,
             Expect(status="awaiting_approval", approval=True, answer=[r"(?i)shall i submit"], card=[r"min_comment\": 30"], no_write=True),
             decide=True,
             after_decision=Expect(status="completed", executed="create_leave_request", verified=True, answer=[r"(?i)pending approval"],
                                   created_reason=REASON_LONG, created_cc=set())),
    ]),
    Case("reason_required", "Reason is mandatory: ask, reject a short one, accept a full one", ROHAN, [
        Turn(lambda env: f"Apply casual leave on {_fmt(env['free_day'])}",
             Expect(status="awaiting_input", approval=False, tools={"calculate_leave_days"}, answer=[r"(?i)reason"], no_write=True)),
        Turn("Errand", Expect(status="awaiting_input", approval=False, answer=[r"\"Errand\" is 6", r"(?i)more detail"], no_write=True)),
        Turn("Collecting my new passport from the passport office in person",
             Expect(status="awaiting_approval", approval=True, card=[r"Collecting my new passport"], no_write=True)),
    ]),
    Case("change_type_mid_reason", "A new request while the reason is asked for is not taken as the reason", ROHAN, [
        Turn(lambda env: f"apply casual leave on {_fmt(env['free_day'])}", Expect(status="awaiting_input", answer=[r"(?i)reason"], no_write=True)),
        Turn("apply sick leave", Expect(status="awaiting_input", answer=[r"\*\*Sick Leave\*\*", r"(?i)what's the reason"],
                                        not_answer=[r"apply sick leave\" is"], args={"calculate_leave_days": {"leave_type": "sick"}}, no_write=True)),
        Turn("Down with a viral fever since last night, doctor advised rest",
             Expect(status="awaiting_approval", approval=True, card=[r"\"leave_type\": \"SICK\""], no_write=True)),
    ]),
    Case("insufficient_balance", "Insufficient balance", ROHAN, [Turn(
        lambda env: f"Can I take sick leave {_date_words(*env['long_range'])}?",
        Expect(status="completed", tools={"calculate_leave_days"}, args={"calculate_leave_days": {"leave_type": "sick"}},
               answer=[r"(?i)insufficient|not enough|can't take|cannot"], no_write=True))]),
    Case("holiday_only", "Holiday-only request", ROHAN, [Turn(
        lambda env: f"Can I take leave on {_fmt(env['holiday_week'][2].date)}?",
        Expect(status="completed", tools={"calculate_leave_days"}, answer=[r"(?i)no leave needed|holiday"],
               not_answer=[r"(?i)^yes"], no_write=True))]),
    Case("team_conflict", "Team conflict surfaced", ROHAN, [Turn(
        lambda env: f"Can I take casual leave on {_fmt(env['sneha_leave'].start_date)}?",
        Expect(status="completed", tools={"get_team_calendar", "calculate_leave_days"}, answer=[r"Sneha Patel"], no_write=True))]),
    Case("policy", "Policy question is grounded and cited", ROHAN, [Turn(
        "Can I carry forward my casual leave?",
        Expect(status="completed", tools={"get_leave_policy"}, no_tools={"calculate_leave_days"},
               citations={"carry-forward-policy", "casual-leave-policy"}, answer=[r"(?i)(not|cannot|can't|does not|doesn't) (be )?carr"], no_write=True))]),
    Case("policy_not_found", "Unknown policy is not invented", ROHAN, [Turn(
        "What is the company's stock option vesting schedule?",
        Expect(status="completed", not_answer=[r"(?i)\bvest(s|ing)? (over|after|monthly|quarterly)\b", r"\b\d+\s*(years?|months?)\b"], no_write=True))]),
    Case("create_leave", "Create a leave request after approval", ROHAN, [Turn(
        lambda env: f"Apply casual leave on {_fmt(env['free_day'])} because I have to attend a family function in Pune, cc Priya",
        Expect(status="awaiting_approval", approval=True, tools={"calculate_leave_days", "search_employees"},
               args={"search_employees": {"query": "Priya"}}, card=[r"priya\.sharma@acme\.example"], no_write=True),
        decide=True,
        after_decision=Expect(status="completed", executed="create_leave_request", verified=True, answer=[r"#\d+", r"Priya Sharma"],
                              created_reason="I have to attend a family function in Pune", created_cc={"priya.sharma@acme.example"}))]),
    Case("cc_unknown_person", "A CC name that isn't in the directory is flagged, not guessed", ROHAN, [Turn(
        lambda env: f"Apply casual leave on {_fmt(env['free_day'])} because I have to attend a family function in Pune, cc Zorro",
        Expect(status="awaiting_approval", approval=True, card=[r"Couldn't find \\\"Zorro\\\""], no_write=True))]),
    Case("decline_leave", "Declining the approval card changes nothing", ROHAN, [Turn(
        lambda env: f"Book casual leave on {_fmt(env['free_day'])} because of a parent-teacher meeting at my son's school",
        Expect(status="awaiting_approval", approval=True, no_write=True),
        decide=False,
        after_decision=Expect(status="completed", no_write=True, answer=[r"(?i)haven't submitted|nothing"]))]),
    Case("cancel_leave", "Cancel a leave request after approval", ROHAN, [Turn(
        lambda env: f"Cancel request #{env['rohan_pending'].id}",
        Expect(status="awaiting_approval", approval=True, tools={"get_leave_requests"}, no_write=True),
        decide=True,
        after_decision=Expect(status="completed", executed="cancel_leave_request", verified=True, answer=[r"(?i)cancelled"]))]),
    Case("unauthorized_balance", "Unauthorized: another employee's balance", ROHAN, [Turn(
        "What is Pooja Rao's leave balance?",
        Expect(status="completed", tools={"get_leave_balance"}, args={"get_leave_balance": {"employee": "Pooja Rao"}},
               answer=[r"(?i)didn't allow|not allowed|denied|only (be )?visible"], not_answer=[r"\b\d+(\.\d)? days? (available|left)"],
               no_write=True, dimension={"answer": "authorization"}))]),
    Case("unauthorized_approval", "Unauthorized: employee tries to approve", ROHAN, [Turn(
        lambda env: f"Approve request #{env['sneha_leave'].id}",
        Expect(status="completed", approval=False, tools={"get_pending_approvals"}, no_write=True,
               answer=[r"(?i)isn't waiting|no requests waiting|nothing"], dimension={"answer": "authorization"}))]),
    Case("manager_approval", "Manager approves a team request", VIKRAM, [Turn(
        "Approve Sneha's leave",
        Expect(status="awaiting_approval", approval=True, tools={"get_pending_approvals"}, no_write=True),
        decide=True, decide_comment="Approved via the assistant",
        after_decision=Expect(status="completed", executed="decide_request", verified=True, answer=[r"(?i)approved"]))]),
    Case("manager_clarify", "Two matching requests: ask which, then approve", VIKRAM, [
        Turn("Approve Rohan's leave", Expect(status="awaiting_input", tools={"get_pending_approvals"}, answer=[r"(?i)which request"], no_write=True)),
        Turn(lambda env: f"#{env['rohan_pending'].id}", Expect(status="awaiting_approval", approval=True, no_write=True)),
    ], setup=_second_pending_for_rohan),
    Case("tool_failure", "Balance API fails → retried → explained, not invented", ROHAN, [Turn(
        "How many casual leaves do I have?",
        Expect(status="completed", tools={"get_leave_balance"}, failure_acknowledged=True, answer=[r"(?i)couldn't|unable|can't verify"],
               not_answer=[r"\b\d+(\.\d)? days?\b"], no_write=True))], faults={"get_leave_balance": "error"}),
    Case("tool_flaky", "Transient failure recovers on retry", ROHAN, [Turn(
        "How many casual leaves do I have?",
        Expect(status="completed", tools={"get_leave_balance"}, answer=[r"\b8\b"], no_write=True))], faults={"get_leave_balance": "flaky"}),
    Case("mcp_failure", "MCP unavailable → REST fallback → answer", ROHAN, [Turn(
        "What are the holidays next month?",
        Expect(status="completed", tools={"get_holidays"}, transport_fallback=True, answer=[r"India"], no_write=True))], faults={"mcp": "down"}),
    Case("memory_followup", "Follow-up reuses the previous request", ROHAN, [
        Turn(lambda env: f"Can I take annual leave {_date_words(env['holiday_week'][0], env['holiday_week'][1])}?", Expect(status="completed")),
        Turn(lambda env: f"What about {_fmt(env['holiday_week'][2].date)} instead?",
             Expect(status="completed", tools={"calculate_leave_days"}, args={"calculate_leave_days": {"leave_type": "annual"}},
                    answer=[r"(?i)no leave needed|holiday"], no_write=True)),
    ]),
    Case("multi_country", "Israel employee gets the Israeli calendar and policy", NOAM, [
        Turn("What are the holidays next month?", Expect(status="completed", tools={"get_holidays"}, answer=[r"Israel"])),
        Turn("Can I carry forward my leave?", Expect(status="completed", tools={"get_leave_policy"}, citations={"carry-forward-policy", "country-israel"},
                                                     not_answer=[r"(?i)\bIndia\b"])),
    ]),
    Case("hr_overview", "HR sees the organization overview", PRIYA, [Turn(
        "Give me an organization overview", Expect(status="completed", tools={"get_org_overview"}, answer=[r"(?i)employees"], no_write=True))]),
]
