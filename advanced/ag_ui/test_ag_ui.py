from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from advanced.ag_ui.server import create_agui_app
from student_agent.resilience import ResilientGateway, RetryPolicy


class _FakeEvidenceSource:
    async def list_tools(self) -> list[str]:
        return ["get_order", "get_payments", "get_policy"]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == "get_order":
            data = {
                "order_id": arguments["order_id"],
                "order_status": "canceled",
            }
        elif tool_name == "get_payments":
            data = {
                "order_id": arguments["order_id"],
                "found": True,
                "payments": [
                    {
                        "payment_reference": "pay_mock_1",
                        "authorization_id": "auth_1",
                        "payment_value": 56.47,
                        "status": "captured",
                    }
                ],
            }
        elif tool_name == "get_policy":
            data = {
                "topic": "refund",
                "canceled_or_unavailable_after_payment": "Refund full amount.",
            }
        else:
            data = {"found": False}
        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": f"ev_MOCK_test_{tool_name}_1234567890123456",
            "case_id": case_id,
            "domain": "order",
            "source_tool": tool_name,
            "data": data,
        }


def _parse_sse(raw_text: str) -> list[dict[str, Any]]:
    events = []
    for block in raw_text.split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _apply_patch(doc: dict[str, Any], delta: list[dict[str, Any]]) -> None:
    for op in delta:
        if op["op"] == "add" and op["path"] == "/timeline/-":
            doc["timeline"].append(op["value"])
        elif op["op"] == "replace" and op["path"] == "/output":
            doc["output"] = op["value"]
        elif op["op"] == "replace" and op["path"] == "/status":
            doc["status"] = op["value"]


def test_agui_ordering_state_patch_and_followup(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    assert (root / "inputs" / "L3A_MOCK_001.json").exists()

    @asynccontextmanager
    async def gw_factory() -> AsyncIterator[ResilientGateway]:
        yield ResilientGateway(_FakeEvidenceSource(), RetryPolicy(max_attempts=2))

    app = create_agui_app(root, gateway_factory=gw_factory)
    client = TestClient(app)

    payload = {
        "threadId": "th_test_1",
        "runId": "run_1",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "Điều tra case L3A_MOCK_001"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    res = client.post("/agent", json=payload)
    assert res.status_code == 200
    events = _parse_sse(res.text)

    # 1. Event ordering invariants
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    assert not any(e["type"] == "RUN_ERROR" for e in events)

    # TOOL_CALL_* completeness per toolCallId
    tc_seq: dict[str, list[str]] = {}
    for ev in events:
        if ev["type"].startswith("TOOL_CALL_"):
            tc_seq.setdefault(ev["toolCallId"], []).append(ev["type"])
    assert tc_seq
    for seq in tc_seq.values():
        assert seq == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"]

    # STEP_STARTED / STEP_FINISHED matching
    step_stack: list[str] = []
    for ev in events:
        if ev["type"] == "STEP_STARTED":
            step_stack.append(ev["stepName"])
        elif ev["type"] == "STEP_FINISHED":
            assert step_stack and step_stack[-1] == ev["stepName"]
            step_stack.pop()
    assert not step_stack

    # TEXT_MESSAGE_START -> CONTENT -> END
    msg_seq: dict[str, list[str]] = {}
    for ev in events:
        if ev["type"].startswith("TEXT_MESSAGE_"):
            msg_seq.setdefault(ev["messageId"], []).append(ev["type"])
    assert msg_seq
    for seq in msg_seq.values():
        assert seq[0] == "TEXT_MESSAGE_START"
        assert seq[-1] == "TEXT_MESSAGE_END"
        assert all(t == "TEXT_MESSAGE_CONTENT" for t in seq[1:-1])

    # 2. Apply STATE_SNAPSHOT + STATE_DELTA
    state: dict[str, Any] = {}
    for ev in events:
        if ev["type"] == "STATE_SNAPSHOT":
            state = ev["snapshot"]
        elif ev["type"] == "STATE_DELTA":
            _apply_patch(state, ev["delta"])
    assert state["status"] == "done"
    assert state["output"]["case_id"] == "L3A_MOCK_001"
    timeline_types = {item["event_type"] for item in state["timeline"]}
    assert {
        "case_received",
        "task_assigned",
        "handoff",
        "verification_completed",
        "case_finalized",
    }.issubset(timeline_types)

    # 3. Follow-up chat question on same threadId
    followup_payload = {
        "threadId": "th_test_1",
        "runId": "run_2",
        "state": state,
        "messages": [{"id": "m2", "role": "user", "content": "Hoàn bao nhiêu?"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    res2 = client.post("/agent", json=followup_payload)
    assert res2.status_code == 200
    events2 = _parse_sse(res2.text)
    assert events2[0]["type"] == "RUN_STARTED"
    assert events2[-1]["type"] == "RUN_FINISHED"
    content2 = "".join(
        ev["delta"] for ev in events2 if ev["type"] == "TEXT_MESSAGE_CONTENT"
    )
    assert "56.47" in content2


def test_agui_solver_error_emits_run_error() -> None:
    root = Path(__file__).resolve().parents[2]

    async def broken_solver(case: dict[str, Any], gw: Any, trace: Any) -> dict[str, Any]:
        del case, gw, trace
        raise NotImplementedError("not implemented")

    @asynccontextmanager
    async def gw_factory() -> AsyncIterator[ResilientGateway]:
        yield ResilientGateway(_FakeEvidenceSource(), RetryPolicy(max_attempts=1))

    app = create_agui_app(root, solver=broken_solver, gateway_factory=gw_factory)
    client = TestClient(app)

    payload = {
        "threadId": "th_err",
        "runId": "run_err",
        "state": {},
        "messages": [{"id": "m1", "role": "user", "content": "L3A_MOCK_001"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    res = client.post("/agent", json=payload)
    assert res.status_code == 200
    events = _parse_sse(res.text)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_ERROR"
    assert not any(e["type"] == "RUN_FINISHED" for e in events)
