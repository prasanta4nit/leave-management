"""Unit tests for the AI assistant's deterministic parts: dates, intent analysis, retrieval, planning."""

from datetime import date

import pytest

from app.ai.context import AgentContext
from app.ai.dates import parse_dates
from app.ai.nlu import analyze
from app.ai.planning import plan
from app.ai.rag import get_retriever
from app.ai.rag.documents import chunk, parse_markdown

TODAY = date(2026, 9, 29)  # a Tuesday
CTX = AgentContext("dev:x", 8, "EMP008", "Rohan Das", "Rohan", "EMPLOYEE", False, "IN", "Engineering", "Vikram Singh", TODAY, "Acme")


@pytest.mark.parametrize("text,start,end,kind", [
    ("Can I take leave from October 12 to October 16?", "2026-10-12", "2026-10-16", "range"),
    ("leave Oct 12-16", "2026-10-12", "2026-10-16", "range"),
    ("19th oct to 23rd oct", "2026-10-19", "2026-10-23", "range"),
    ("What about October 20 instead?", "2026-10-20", "2026-10-20", "single"),
    ("Mon-Wed next week", "2026-10-05", "2026-10-07", "range"),
    ("next Monday", "2026-10-05", "2026-10-05", "single"),
    ("this friday", "2026-10-02", "2026-10-02", "single"),
    ("Dec 30 to Jan 2", "2026-12-30", "2027-01-02", "range"),
    ("January 5", "2027-01-05", "2027-01-05", "single"),
    ("I want to take leave next week", "2026-10-05", "2026-10-11", "window"),
    ("holidays next month", "2026-10-01", "2026-10-31", "window"),
])
def test_dates(text, start, end, kind):
    s = parse_dates(text, TODAY)
    assert (s.start.isoformat(), s.end.isoformat(), s.kind) == (start, end, kind)


def test_weekday_range_resolves_inside_the_clarified_window():
    s = parse_dates("Monday to Wednesday", TODAY, window=(date(2026, 10, 12), date(2026, 10, 18)))
    assert (s.start, s.end) == (date(2026, 10, 12), date(2026, 10, 14))


def test_may_is_not_a_month_when_it_is_a_verb():
    assert parse_dates("may I take leave", TODAY).kind == "none"


@pytest.mark.parametrize("text,intent", [
    ("How many casual leaves do I have?", "leave_balance"),
    ("What are the holidays next month?", "holidays"),
    ("Can I take leave from October 12 to October 16?", "leave_eligibility"),
    ("Can I apply for leave on Friday?", "leave_eligibility"),
    ("Apply casual leave on Oct 19", "apply_leave"),
    ("I want to take leave next week", "apply_leave"),
    ("Can I carry forward my casual leave?", "policy_question"),
    ("Can I cancel an approved leave?", "policy_question"),
    ("who can approve my leave?", "policy_question"),
    ("Cancel request #13", "cancel_leave"),
    ("Show pending approvals", "pending_approvals"),
    ("Approve Sneha's leave", "approve_request"),
    ("Reject request 12 because of the release", "reject_request"),
    ("Who is on leave next week?", "team_calendar"),
    ("Is my leave still pending approval?", "leave_requests"),
    ("Is my manager on leave?", "team_calendar"),
])
def test_intents(text, intent):
    assert analyze(text, CTX, {})["type"] == intent


def test_own_name_is_never_treated_as_someone_else():
    assert analyze("What is Rohan's leave balance?", CTX, {})["employee"] is None
    assert analyze("What is Pooja Rao's leave balance?", CTX, {})["employee"] == "Pooja Rao"


def test_follow_up_keeps_intent_and_replaces_dates():
    first = analyze("Can I take casual leave from October 12 to October 16?", CTX, {})
    follow = analyze("What about October 20 instead?", CTX, {"slots": {"intent": first}})
    assert follow["type"] == "leave_eligibility" and follow["leave_type"] == "casual"
    assert follow["start_date"] == follow["end_date"] == "2026-10-20"


def test_follow_up_never_repeats_a_write_action():
    first = analyze("Cancel my leave on October 9", CTX, {})
    follow = analyze("What about October 12?", CTX, {"slots": {"intent": first}})
    assert follow["type"] == "leave_eligibility"


def test_clarification_answer_completes_the_pending_request():
    first = analyze("I want to take leave next week", CTX, {})
    assert first["start_date"] is None and first["window"]["label"] == "next week"
    p = plan(first, CTX)
    assert p["clarify"]["missing"] == "dates" and "Monday to Friday" in p["clarify"]["suggestions"]
    pending = {"intent": first, "missing": "dates", "window": first["window"]}
    reply = analyze("Monday to Wednesday", CTX, {"pending_clarification": pending})
    assert (reply["type"], reply["start_date"], reply["end_date"]) == ("apply_leave", "2026-10-05", "2026-10-07")
    # A new question abandons the pending one.
    assert analyze("How many casual leaves do I have?", CTX, {"pending_clarification": pending})["type"] == "leave_balance"


def test_planner_selects_only_what_the_intent_needs():
    needs = lambda text: [n["need"] for n in plan(analyze(text, CTX, {}), CTX)["needs"]]  # noqa: E731
    assert needs("How many casual leaves do I have?") == ["leave_balance"]
    assert needs("What are the holidays next month?") == ["holidays"]
    assert set(needs("Can I take leave from October 12 to October 16?")) == {
        "leave_balance", "holidays", "leave_policy", "team_calendar", "leave_calculation", "leave_types"}


def test_planner_forces_the_dry_run_before_any_submission():
    intent = {**analyze("Apply casual leave on Oct 19", CTX, {}), "needs": ["leave_balance"]}  # as if a model proposed less
    assert "leave_calculation" in [n["need"] for n in plan(intent, CTX)["needs"]]


def test_policy_chunks_carry_section_numbers_and_countries():
    doc = parse_markdown("---\nid: t\ntitle: T\ncountries: ALL\n---\n# T\n## 4. Rules\n### 4.2 India\n<!-- countries: IN -->\nCasual leave lapses.\n")
    (c,) = chunk(doc)
    assert (c.section, c.countries, c.doc_id) == ("4.2", ["IN"], "t")


def test_retrieval_is_country_filtered_and_refuses_off_topic_questions():
    r = get_retriever()
    top = r.search("Can I carry forward my casual leave?", "IN", ["CASUAL"])[0]
    assert top.chunk.doc_id in ("casual-leave-policy", "carry-forward-policy")
    israel = r.search("Can I carry forward my leave?", "IL")
    assert israel and all("IN" not in h.chunk.countries for h in israel)
    assert r.search("What is the stock option vesting schedule?", "IN") == []


@pytest.mark.parametrize("reply,intent,leave_type,reason", [
    # a new request or question is not the answer to "what's the reason?"
    ("apply sick leave", "apply_leave", "sick", None),
    ("sick leave", "apply_leave", "sick", None),
    ("How many casual leaves do I have?", "leave_balance", "casual", None),
    ("Can I take leave next week instead", "leave_eligibility", None, None),
    # a statement is, even when it mentions holidays or starts with "can't"
    ("Holiday in Goa with family for a week", "apply_leave", "casual", "Holiday in Goa with family for a week"),
    ("Can't come in, fever since last night", "apply_leave", "casual", "Can't come in, fever since last night"),
])
def test_reply_to_the_reason_question(reply, intent, leave_type, reason):
    first = analyze("apply casual leave tomorrow", CTX, {})
    got = analyze(reply, CTX, {"pending_clarification": {"intent": first, "missing": "reason", "window": None}})
    assert (got["type"], got["leave_type"], got["reason"]) == (intent, leave_type, reason)
    if intent == "apply_leave":
        assert got["start_date"] == "2026-09-30"  # the day being discussed is kept
