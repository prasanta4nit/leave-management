"""End-to-end tests of the AI assistant through its HTTP API, plus the evaluation suite."""

import asyncio
import json
from datetime import date, timedelta

from app.ai.brains import ClaudeBrain, echo_blocks
from app.ai.evals.runner import run
from app.ai.mcp_server import build_server
from app.ai.tools import SPECS, ToolExecutor

from .conftest import EMPLOYEE, HR, MANAGER, OTHER, REASON


def chat(client, message, headers, conversation_id=None):
    r = client.post("/api/v1/ai/chat", json={"message": message, "conversation_id": conversation_id}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def tools_of(d):
    return [t["tool"] for t in d["trace"] if t.get("tool") and t["node"] == "execute_tools"]


def test_evaluation_suite_passes_with_rule_brain():
    report = asyncio.run(run("rules"))
    failed = {r["id"]: [c for c in r["checks"] if not c["ok"]] for r in report["results"] if not r["passed"]}
    assert not failed, json.dumps(failed, indent=2)
    assert set(report["dimensions"]) == {"tool_selection", "tool_arguments", "policy_grounding", "authorization", "human_approval",
                                         "final_answer", "error_handling"}


def test_requires_authentication(client):
    assert client.post("/api/v1/ai/chat", json={"message": "hi"}).status_code == 401


def test_balance_question_calls_only_the_balance_tool(client):
    d = chat(client, "How many casual leaves do I have?", EMPLOYEE)
    assert d["status"] == "completed" and tools_of(d) == ["get_leave_balance"]
    assert "Casual Leave" in d["messages"][-1]["content"]
    assert [t["node"] for t in d["trace"]][:3] == ["context", "intent", "planner"]
    assert all("thinking" not in json.dumps(t).lower() for t in d["trace"])  # trace is status, never reasoning


def test_leave_request_waits_for_approval_then_executes_and_verifies(client):
    d = chat(client, "I want to take leave next week", EMPLOYEE)
    assert d["status"] == "awaiting_input" and not tools_of(d)
    conv = d["conversation_id"]
    d = chat(client, "Monday to Wednesday", EMPLOYEE, conv)
    assert d["status"] == "awaiting_input" and "reason" in d["messages"][-1]["content"]  # LeaveDesk requires one
    d = chat(client, REASON, EMPLOYEE, conv)
    assert d["status"] == "awaiting_approval" and d["approval"]["type"] == "create_leave"
    assert d["approval"]["args"]["reason"] == REASON and d["approval"]["min_comment"] == 30
    before = len(client.get("/api/leaves/my", headers=EMPLOYEE).json())

    # The conversation shows the pending card; a stranger cannot see or approve it.
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=EMPLOYEE).json()["pending_action"]["id"] == d["approval"]["id"]
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=OTHER).status_code == 404
    assert client.post(f"/api/v1/ai/chat/{conv}/approval", json={"action_id": d["approval"]["id"], "approved": True}, headers=OTHER).status_code == 404
    assert len(client.get("/api/leaves/my", headers=EMPLOYEE).json()) == before  # nothing submitted yet

    r = client.post(f"/api/v1/ai/chat/{conv}/approval", json={"action_id": d["approval"]["id"], "approved": True}, headers=EMPLOYEE)
    assert r.status_code == 200
    done = r.json()
    assert done["status"] == "completed" and "Verified" in done["messages"][-1]["content"]
    assert [t["node"] for t in done["trace"]][-3:] == ["execute_action", "verify", "respond"]
    after = client.get("/api/leaves/my", headers=EMPLOYEE).json()
    assert len(after) == before + 1 and after[0]["status"] == "PENDING"

    # A second click on the same card is rejected; nothing is submitted twice.
    again = client.post(f"/api/v1/ai/chat/{conv}/approval", json={"action_id": d["approval"]["id"], "approved": True}, headers=EMPLOYEE)
    assert again.status_code == 409
    assert len(client.get("/api/leaves/my", headers=EMPLOYEE).json()) == before + 1


def next_week_card(client, headers=EMPLOYEE, reason=REASON):
    d = chat(client, "I want to take leave next week", headers)
    d = chat(client, "Monday to Tuesday", headers, d["conversation_id"])
    d = chat(client, reason, headers, d["conversation_id"])
    assert d["status"] == "awaiting_approval", d["messages"][-1]["content"]
    return d


def test_moving_on_drops_the_pending_action(client):
    d = next_week_card(client)
    conv = d["conversation_id"]
    # Asking something else drops the pending action instead of executing it.
    before = len(client.get("/api/leaves/my", headers=EMPLOYEE).json())
    d2 = chat(client, "What are the holidays next month?", EMPLOYEE, conv)
    assert d2["status"] == "completed"
    assert client.get(f"/api/v1/ai/conversations/{conv}", headers=EMPLOYEE).json()["pending_action"] is None
    assert len(client.get("/api/leaves/my", headers=EMPLOYEE).json()) == before


def test_yes_in_chat_approves_the_pending_card(client):
    d = next_week_card(client)
    d = chat(client, "yes", EMPLOYEE, d["conversation_id"])
    assert d["status"] == "completed" and "submitted" in d["messages"][-1]["content"]


def test_card_edits_to_reason_and_cc_are_validated_and_stored(client):
    d = next_week_card(client)
    conv, card = d["conversation_id"], d["approval"]
    # A reason edited below LeaveDesk's minimum is refused before anything is written.
    before = len(client.get("/api/leaves/my", headers=EMPLOYEE).json())
    r = client.post(f"/api/v1/ai/chat/{conv}/approval", json={"action_id": card["id"], "approved": True, "comment": "Too short"}, headers=EMPLOYEE).json()
    assert "at least 30 characters" in r["messages"][-1]["content"]
    assert len(client.get("/api/leaves/my", headers=EMPLOYEE).json()) == before

    d = next_week_card(client)
    conv, card = d["conversation_id"], d["approval"]
    reason = "Moving house across the city, need two days to pack and move"
    r = client.post(f"/api/v1/ai/chat/{conv}/approval", headers=EMPLOYEE, json={
        "action_id": card["id"], "approved": True, "comment": reason, "cc_emails": ["Priya.Sharma@acme.example", "priya.sharma@acme.example"]}).json()
    assert r["status"] == "completed", r["messages"][-1]["content"]
    leave_id = int(r["messages"][-1]["content"].split("#")[1].split()[0])
    stored = client.get(f"/api/leaves/{leave_id}", headers=EMPLOYEE).json()
    assert stored["reason"] == reason and stored["cc_emails"] == ["priya.sharma@acme.example"]


def test_outside_cc_address_is_refused_by_leavedesk(client):
    d = next_week_card(client)
    r = client.post(f"/api/v1/ai/chat/{d['conversation_id']}/approval", headers=EMPLOYEE, json={
        "action_id": d["approval"]["id"], "approved": True, "cc_emails": ["someone@gmail.com"]}).json()
    assert "company addresses" in r["messages"][-1]["content"] and "Nothing was changed" in r["messages"][-1]["content"]


def test_cc_names_are_resolved_through_the_directory(client):
    d = chat(client, "I want to take leave next week", EMPLOYEE)
    d = chat(client, "Monday to Tuesday", EMPLOYEE, d["conversation_id"])
    d = chat(client, f"{REASON}, cc Priya and my manager", EMPLOYEE, d["conversation_id"])
    assert d["status"] == "awaiting_approval"
    assert set(d["approval"]["cc"]) == {"priya.sharma@acme.example", "vikram.singh@acme.example"}
    assert d["approval"]["args"]["reason"] == REASON  # the CC clause is not part of the reason


def test_sse_stream(client):
    with client.stream("POST", "/api/v1/ai/chat", json={"message": "What are the holidays next month?"},
                       headers={**EMPLOYEE, "Accept": "text/event-stream"}) as s:
        assert s.headers["content-type"].startswith("text/event-stream")
        events = [line.split(": ", 1)[1] for line in s.iter_lines() if line.startswith("event:")]
    assert events[0] == "run" and "trace" in events and "message" in events and events[-1] == "done"


def test_backend_enforces_authorization_not_the_agent(client):
    d = chat(client, "What is Pooja Rao's leave balance?", EMPLOYEE)
    errors = [t for t in d["trace"] if t.get("tool") == "get_leave_balance" and t["status"] == "error"]
    assert errors and "Access denied" in errors[0]["summary"]
    # The manager of the same employee may see it (the backend decides, the agent is identical).
    d = chat(client, "What is Rohan Das's leave balance?", MANAGER)
    assert any(t.get("tool") == "get_leave_balance" and t["status"] == "ok" for t in d["trace"])


def test_hr_only_endpoints(client):
    assert client.get("/api/v1/ai/admin/metrics", headers=EMPLOYEE).status_code == 403
    assert client.get("/api/v1/ai/admin/metrics", headers=HR).status_code == 200
    assert client.put("/api/v1/ai/policies/remote-work", json={"markdown": "# X\n## 1. Rule\nSomething long enough."}, headers=EMPLOYEE).status_code == 403


def test_policy_library_and_hr_upload(client):
    docs = client.get("/api/v1/ai/policies", headers=EMPLOYEE).json()
    assert {"leave-policy", "carry-forward-policy", "maternity-leave-policy"} <= {d["id"] for d in docs}
    doc = client.get("/api/v1/ai/policies/carry-forward-policy", headers=EMPLOYEE).json()
    assert any(s["number"] == "4.2" for s in doc["sections"])
    md = "---\ntitle: Travel Policy\ncountries: ALL\n---\n# Travel Policy\n## 1. Per diem\nThe travel per diem is 50 dollars for business trips.\n"
    r = client.put("/api/v1/ai/policies/travel-policy", json={"markdown": md}, headers=HR)
    assert r.status_code == 200, r.text
    d = chat(client, "What is the travel per diem policy?", EMPLOYEE)
    assert any(c["doc_id"] == "travel-policy" for c in d["messages"][-1]["citations"])
    assert client.delete("/api/v1/ai/policies/travel-policy", headers=HR).status_code == 200
    assert client.delete("/api/v1/ai/policies/leave-policy", headers=HR).status_code == 400  # built-in


def test_conversations_are_listed_per_employee(client):
    d = chat(client, "hi", EMPLOYEE)
    mine = {c["id"] for c in client.get("/api/v1/ai/conversations", headers=EMPLOYEE).json()}
    theirs = {c["id"] for c in client.get("/api/v1/ai/conversations", headers=OTHER).json()}
    assert d["conversation_id"] in mine and d["conversation_id"] not in theirs
    assert client.delete(f"/api/v1/ai/conversations/{d['conversation_id']}", headers=OTHER).status_code == 404
    assert client.delete(f"/api/v1/ai/conversations/{d['conversation_id']}", headers=EMPLOYEE).status_code == 200


def test_mcp_server_lists_every_tool_with_safety_annotations():
    from mcp.shared.memory import create_connected_server_and_client_session

    async def listed():
        async with create_connected_server_and_client_session(build_server({"x-dev-user": "rohan.das@acme.example"})) as s:
            return (await s.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(listed())}
    assert set(tools) == {s.mcp_name for s in SPECS}
    assert tools["leave.get_balance"].annotations.readOnlyHint is True
    assert tools["leave.create_request"].annotations.readOnlyHint is False
    assert "leave_type" not in tools["leave.get_balance"].inputSchema["required"]  # optional over MCP


def test_mcp_and_direct_transports_agree():
    async def both():
        args = {"leave_type": "casual", "year": None, "employee": None}
        mcp = await ToolExecutor({"x-dev-user": "rohan.das@acme.example"}, transport="mcp").call("get_leave_balance", args)
        direct = await ToolExecutor({"x-dev-user": "rohan.das@acme.example"}, transport="direct").call("get_leave_balance", args)
        return mcp, direct

    mcp, direct = asyncio.run(both())
    assert mcp.transport == "mcp" and direct.transport == "direct"
    assert mcp.data == direct.data


# ---- Claude brain, with a fake Anthropic client (no network) ---------------------

class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def model_dump(self, **_):
        return dict(self.__dict__)


class _Resp:
    def __init__(self, content, stop_reason="end_turn", parsed=None):
        self.content, self.stop_reason, self.parsed_output = content, stop_reason, parsed


_d = date.today() + timedelta(days=21)
DAY = (_d + timedelta(days=(7 - _d.weekday()) % 7 + 1)).isoformat()  # a Tuesday three weeks out


class _FakeMessages:
    def __init__(self):
        self.calls = []

    async def parse(self, **kw):
        from app.ai.brains import IntentOut

        self.calls.append(("parse", kw))
        return _Resp([], parsed=IntentOut(
            intent="leave_eligibility", leave_type=None, start_date=DAY, end_date=DAY, dates_vague=False, window_start=None, window_end=None,
            window_label=None, half_day_session=None, request_id=None, employee=None, query=None, reason=None, status=None, year=None,
            scope=None, followup=False, information_needed=["leave_types", "leave_calculation"], clarification_question=None, cc=[]))

    async def create(self, **kw):
        self.calls.append(("create", kw))
        n = len([c for c in self.calls if c[0] == "create"])
        if n == 1:
            return _Resp([_Block(type="thinking", thinking="", signature="sig"),
                          _Block(type="tool_use", id="tu_1", name="get_leave_types", input={})], stop_reason="tool_use")
        if n == 2:
            return _Resp([_Block(type="tool_use", id="tu_2", name="calculate_leave_days", input={
                "leave_type": "casual", "start_date": DAY, "end_date": DAY, "duration": None, "half_day_session": None, "exclude_request_id": None}),
                _Block(type="tool_use", id="tu_3", name="create_leave_request", input={
                    "leave_type": "casual", "start_date": DAY, "end_date": DAY, "duration": None, "half_day_session": None, "reason": None})],
                stop_reason="tool_use")
        return _Resp([_Block(type="text", text="done")])

    def stream(self, **kw):
        self.calls.append(("stream", kw))
        messages = self

        class _S:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            @property
            async def text_stream(self):
                for t in ("Yes, ", "that works."):
                    yield t

            async def get_final_message(self):
                return _Resp([_Block(type="text", text="Yes, that works.")])

        messages.last_stream = _S()
        return messages.last_stream


def test_claude_brain_flow_with_fake_client(client, monkeypatch):
    fake = _FakeMessages()

    def fake_brain(kind=None):
        b = ClaudeBrain.__new__(ClaudeBrain)
        import anthropic

        from app.ai.brains import RuleBrain
        from app.ai.config import get_ai_settings

        b._anthropic, b.s, b.rules, b.notes = anthropic, get_ai_settings(), RuleBrain(), []
        b.client = type("C", (), {"messages": fake})()
        return b

    monkeypatch.setattr("app.ai.service.get_brain", fake_brain)
    before = len(client.get("/api/leaves/my", headers=EMPLOYEE).json())
    d = chat(client, "Could I take a day off then?", EMPLOYEE)
    assert d["status"] == "completed" and d["brain"] == "claude"
    assert d["messages"][-1]["content"] == "Yes, that works."
    assert d["tokens"] == 2  # streamed
    # Claude checked one leave type and said "done"; the remaining candidate was forced (a required step).
    assert [k for k, _ in fake.calls] == ["parse", "create", "create", "create", "stream"]
    assert any("calculate_leave_days*" in t["summary"] for t in d["trace"] if t["node"] == "select")
    first = fake.calls[1][1]
    assert all(not t["name"].startswith(("create_", "cancel_", "decide_")) for t in first["tools"])  # the model gets no write tools
    assert all(t["strict"] for t in first["tools"]) and first["tool_choice"] == {"type": "auto"}
    assert first["extra_body"] == {"fallbacks": "default"} and first["output_config"] == {"effort": "medium"}
    second = fake.calls[2][1]["messages"]
    assert second[1]["content"][0]["type"] == "thinking"  # thinking blocks are echoed back unchanged
    assert second[2]["content"][0] == {**second[2]["content"][0], "type": "tool_result", "tool_use_id": "tu_1"}
    # A write tool requested by the model is blocked, never executed.
    blocked = [t for t in d["trace"] if t.get("tool") == "create_leave_request"]
    assert blocked and blocked[0]["status"] == "error"
    assert len(client.get("/api/leaves/my", headers=EMPLOYEE).json()) == before


def test_echo_drops_blocks_before_a_fallback_boundary():
    blocks = [_Block(type="thinking", thinking="", signature="a"), _Block(type="text", text="partial"),
              _Block(type="fallback", **{"from": {"model": "x"}, "to": {"model": "y"}}), _Block(type="thinking", thinking="", signature="b"),
              _Block(type="tool_use", id="t", name="n", input={})]
    assert [b["type"] for b in echo_blocks(blocks)] == ["text", "thinking", "tool_use"]


class _LazyClaude(_FakeMessages):
    """A model that skips every tool: the required steps must still run."""

    async def create(self, **kw):
        self.calls.append(("create", kw))
        return _Resp([_Block(type="text", text="done")])


def test_required_steps_run_even_when_the_model_calls_no_tools(client, monkeypatch):
    fake = _LazyClaude()

    def fake_brain(kind=None):
        import anthropic

        from app.ai.brains import RuleBrain
        from app.ai.config import get_ai_settings

        b = ClaudeBrain.__new__(ClaudeBrain)
        b._anthropic, b.s, b.rules, b.notes = anthropic, get_ai_settings(), RuleBrain(), []
        b.client = type("C", (), {"messages": fake})()
        return b

    monkeypatch.setattr("app.ai.service.get_brain", fake_brain)
    d = chat(client, "Could I take a day off then?", EMPLOYEE)
    ran = [t["tool"] for t in d["trace"] if t["node"] == "execute_tools"]
    assert "get_leave_types" in ran and "calculate_leave_days" in ran  # forced, not skipped
    analysis = [t for t in d["trace"] if t["node"] == "analyze"][-1]
    assert "could not be verified" not in analysis["summary"]
    assert len([t for t in d["trace"] if t["node"] == "select"]) <= 3  # no spinning until the round cap
