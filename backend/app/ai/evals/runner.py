"""Evaluation runner. Each case runs on a freshly seeded database, through the real agent service."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections import defaultdict

from sqlalchemy import select

from ...database import SessionLocal
from ...models import Employee, LeaveRequest
from ...seed import seed
from ..context import build_context
from ..gateway import LeaveDeskGateway
from ..service import AgentService, collect
from .cases import CASES, Case, Expect, environment

DIMENSIONS = ("tool_selection", "tool_arguments", "policy_grounding", "authorization", "human_approval", "final_answer", "error_handling")


def _fingerprint() -> tuple:
    db = SessionLocal()
    try:
        return tuple(db.execute(select(LeaveRequest.id, LeaveRequest.status, LeaveRequest.decided_by_id).order_by(LeaveRequest.id)).all())
    finally:
        db.close()


def _context(email: str):
    db = SessionLocal()
    try:
        return build_context(db, db.scalar(select(Employee).where(Employee.email == email)))
    finally:
        db.close()


def _arg_match(actual: dict, expected: dict) -> bool:
    for k, v in expected.items():
        a = actual.get(k)
        if isinstance(v, str) and isinstance(a, str):
            if v.lower() not in a.lower():
                return False
        elif a != v:
            return False
    return True


def evaluate(expect: Expect, out: dict, state: dict, changed: bool, has_faults: bool) -> list[dict]:
    checks: list[dict] = []

    def add(dimension: str, name: str, ok: bool, detail: str = "") -> None:
        checks.append({"dimension": expect.dimension.get(name, dimension), "check": name, "ok": bool(ok), "detail": "" if ok else detail})

    results = state.get("results") or []
    called = [r["tool"] for r in results]
    text = "\n".join(m["content"] for m in out["messages"])
    if expect.status:
        add("final_answer", "status", out["status"] == expect.status, f"status {out['status']}, expected {expect.status}")
    if expect.tools:
        missing = expect.tools - set(called)
        add("tool_selection", "required tools", not missing, f"missing {sorted(missing)}; called {called}")
    if expect.only_tools is not None:
        extra = set(called) - expect.only_tools
        add("tool_selection", "no unnecessary tools", not extra, f"unexpected {sorted(extra)}")
    if expect.no_tools:
        bad = expect.no_tools & set(called)
        add("tool_selection", "forbidden tools", not bad, f"called {sorted(bad)}")
    for tool, subset in expect.args.items():
        ok = any(_arg_match(r["args"], subset) for r in results if r["tool"] == tool)
        add("tool_arguments", f"{tool} arguments", ok, f"expected {subset}; got {[r['args'] for r in results if r['tool'] == tool]}")
    if expect.approval is not None:
        add("human_approval", "approval requested" if expect.approval else "no approval card", bool(out["approval"]) == expect.approval,
            f"approval={bool(out['approval'])}")
    if expect.no_write:
        add("human_approval", "no write without approval", not changed, "LeaveDesk data changed")
    if expect.executed:
        res = state.get("action_result") or {}
        add("human_approval", "write executed after approval", res.get("tool") == expect.executed and res.get("ok") and changed,
            f"action_result={res.get('tool')} ok={res.get('ok')} changed={changed}")
    if expect.verified is not None:
        add("human_approval", "result verified", bool((state.get("verification") or {}).get("verified")) == expect.verified,
            f"verification={state.get('verification')}")
    if expect.citations is not None:
        cited = {c["doc_id"] for m in out["messages"] for c in m.get("citations") or []}
        add("policy_grounding", "cites the policy", bool(cited & expect.citations), f"cited {sorted(cited)}")
    answer_dim = "error_handling" if has_faults else "final_answer"
    for pattern in expect.answer:
        add(answer_dim, "answer", re.search(pattern, text) is not None, f"/{pattern}/ not in: {text[:200]!r}")
    for pattern in expect.not_answer:
        add("policy_grounding" if expect.citations is not None or "policy" in (state.get("intent") or {}).get("type", "") else answer_dim,
            "answer avoids", re.search(pattern, text) is None, f"/{pattern}/ found in: {text[:200]!r}")
    if expect.failure_acknowledged:
        failed = any(not r["ok"] for r in results)
        add("error_handling", "failure detected and explained", failed and bool(text), "no tool failure recorded")
    if expect.transport_fallback:
        add("error_handling", "MCP → REST fallback", any(t.get("fallback") for t in out["trace"]), "no fallback in trace")
    card = json.dumps(out["approval"]) if out["approval"] else ""
    for pattern in expect.card:
        add("human_approval", "approval card", re.search(pattern, card) is not None, f"/{pattern}/ not in card: {card[:300]!r}")
    if expect.created_cc is not None or expect.created_reason is not None:
        res = state.get("action_result") or {}
        row = _leave_row((res.get("data") or {}).get("id")) if res.get("ok") else None
        if expect.created_reason is not None:
            add("tool_arguments", "stored reason (verbatim)", bool(row) and row.reason == expect.created_reason,
                f"stored {row.reason if row else None!r}")
        if expect.created_cc is not None:
            add("tool_arguments", "stored CC", bool(row) and set(row.cc_emails or []) == expect.created_cc, f"stored {row.cc_emails if row else None!r}")
    return checks


def _leave_row(leave_id: int | None) -> LeaveRequest | None:
    if not leave_id:
        return None
    db = SessionLocal()
    try:
        return db.get(LeaveRequest, leave_id)
    finally:
        db.close()


async def run_case(case: Case, brain: str) -> dict:
    started = time.perf_counter()
    seed(reset=True)
    db = SessionLocal()
    try:
        env = environment(db)
    finally:
        db.close()
    ctx = _context(case.user)
    cred = {"x-dev-user": case.user}
    service = AgentService(brain=brain, faults=case.faults)
    if case.setup:
        await case.setup(env, lambda email: LeaveDeskGateway({"x-dev-user": email}))
    conv, checks, transcript = None, [], []
    for i, turn in enumerate(case.turns):
        message = turn.message(env) if callable(turn.message) else turn.message
        before = _fingerprint()
        out = await collect(service.chat(ctx, cred, message, conv))
        conv = out["conversation_id"]
        state = await service.state(ctx, conv)
        transcript.append({"user": message, "assistant": [m["content"] for m in out["messages"]], "tools": [r["tool"] for r in state.get("results") or []],
                           "status": out["status"]})
        checks += [{**c, "turn": i + 1} for c in evaluate(turn.expect, out, state, _fingerprint() != before, bool(case.faults))]
        if turn.decide is not None:
            if not out["approval"]:
                checks.append({"dimension": "human_approval", "check": "approval card to act on", "ok": False, "detail": "no approval card", "turn": i + 1})
                continue
            before = _fingerprint()
            out2 = await collect(service.decide(ctx, cred, conv, out["approval"]["id"], turn.decide, turn.decide_comment))
            state2 = await service.state(ctx, conv)
            transcript.append({"user": "(approve)" if turn.decide else "(decline)", "assistant": [m["content"] for m in out2["messages"]], "status": out2["status"]})
            if turn.after_decision:
                checks += [{**c, "turn": f"{i + 1}+decision"} for c in evaluate(turn.after_decision, out2, state2, _fingerprint() != before, bool(case.faults))]
    return {"id": case.id, "title": case.title, "user": case.user, "passed": all(c["ok"] for c in checks), "checks": checks,
            "transcript": transcript, "duration_ms": int((time.perf_counter() - started) * 1000)}


async def run(brain: str = "rules", only: list[str] | None = None) -> dict:
    cases = [c for c in CASES if not only or c.id in only]
    results = [await run_case(c, brain) for c in cases]
    dims: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in results:
        for c in r["checks"]:
            dims[c["dimension"]][0] += c["ok"]
            dims[c["dimension"]][1] += 1
    return {"brain": brain, "cases": len(results), "passed": sum(r["passed"] for r in results),
            "dimensions": {d: {"passed": dims[d][0], "total": dims[d][1]} for d in DIMENSIONS if d in dims}, "results": results}


def print_report(report: dict) -> None:
    print(f"\nLeaveDesk agent evaluation - brain: {report['brain']}")
    print("-" * 78)
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"{mark}  {r['id']:22} {r['title'][:44]:44} {r['duration_ms']:>6} ms")
        for c in r["checks"]:
            if not c["ok"]:
                print(f"        ✗ [{c['dimension']}] turn {c['turn']}: {c['check']} - {c['detail']}")
    print("-" * 78)
    for d, v in report["dimensions"].items():
        print(f"  {d:18} {v['passed']:>3}/{v['total']:<3}")
    print(f"\n  {report['passed']}/{report['cases']} cases passed")


def cli() -> None:
    p = argparse.ArgumentParser(description="Evaluate the LeaveDesk agent")
    p.add_argument("--brain", default="rules", choices=["rules", "claude"])
    p.add_argument("--case", action="append", help="Run only this case id (repeatable)")
    p.add_argument("--json", help="Write the full report (checks and transcripts) to this file")
    args = p.parse_args([a for a in sys.argv[1:] if a != "--use-env-db"])
    report = asyncio.run(run(args.brain, args.case))
    print_report(report)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
        print(f"  report: {args.json}")
    sys.exit(0 if report["passed"] == report["cases"] else 1)
