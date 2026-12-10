from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.types import TextResourceContents

from advanced.mcp_apps.server import RESOURCE_URI, create_case_review_server


def _seed_workspace(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir()
    (tmp_path / "traces").mkdir()

    out_ok = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": "L3A_MOCK_001",
        "assessment": {
            "primary_issue": "canceled_order_paid",
            "case_status": "action_required",
            "confidence": 0.95,
        },
        "affected_entities": {
            "order_ids": ["ord_1"],
            "item_ids": [],
            "seller_ids": [],
            "payment_references": ["pay_1"],
            "shipment_ids": [],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "CANCELED_ORDER_CAPTURED", "rank": 1}],
            "responsible_parties": [{"party_type": "platform", "party_id": None}],
        },
        "evidence_refs": ["ev_MOCK_valid_ref_1234567890", "ev_MOCK_unlinked_ref_1234567890"],
        "data_conflicts": [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 56.47,
            "refund_lines": [
                {"reason_code": "CANCELED_ORDER_CAPTURED", "amount_brl": 56.47, "entity_id": "ord_1"}
            ],
        },
        "resolution_actions": ["ISSUE_FULL_REFUND"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_001.json").write_text(
        json.dumps(out_ok), encoding="utf-8"
    )

    trace_events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_1",
            "case_id": "L3A_MOCK_001",
            "event_type": "task_assigned",
            "occurred_at": "2026-12-10T10:00:00Z",
            "actor": "coordinator",
            "target": "order-agent",
            "decision_code": "LOOKUP_ORDER",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_2",
            "case_id": "L3A_MOCK_001",
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T10:00:01Z",
            "actor": "order-agent",
            "tool_name": "get_order",
            "evidence_refs": ["ev_MOCK_valid_ref_1234567890"],
        },
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(e) for e in trace_events) + "\n", encoding="utf-8"
    )


def test_mcp_apps_case_review_end_to_end(tmp_path: Path) -> None:
    _seed_workspace(tmp_path)
    server = create_case_review_server(tmp_path)

    async def scenario() -> None:
        async with Client(server) as c:
            tools_res = await c.list_tools()
            tools = {t.name: t for t in tools_res.tools}
            assert "review_case" in tools
            assert tools["review_case"].meta["ui"]["resourceUri"] == RESOURCE_URI
            assert "flag_case" in tools
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            assert "list_cases" in tools
            assert "list_flagged" in tools

            res = await c.read_resource(RESOURCE_URI)
            assert res.contents
            content = res.contents[0]
            assert isinstance(content, TextResourceContents)
            assert content.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in content.text
            assert "innerHTML" not in content.text

            rev = await c.call_tool("review_case", {"case_id": "L3A_MOCK_001"})
            assert rev.content
            sc = rev.structured_content
            assert sc is not None
            ev_map = {item["evidence_ref"]: item["consumed_by"] for item in sc["evidence_refs"]}
            assert ev_map["ev_MOCK_valid_ref_1234567890"] == "order-agent"
            assert ev_map["ev_MOCK_unlinked_ref_1234567890"] == "không liên kết"
            assert len(sc["timeline"]) == 2

            bad = await c.call_tool("review_case", {"case_id": "../secrets"})
            assert bad.is_error is True

            await c.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_HUMAN_REVIEW"}
            )
            await c.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_001", "reason_code": "NEEDS_HUMAN_REVIEW"}
            )
            flags_lines = [
                line
                for line in (tmp_path / "review" / "flags.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            assert len(flags_lines) == 1

            listed = await c.call_tool("list_cases", {})
            assert "L3A_MOCK_001" in listed.content[0].text
            flagged = await c.call_tool("list_flagged", {})
            assert "NEEDS_HUMAN_REVIEW" in flagged.content[0].text

    asyncio.run(scenario())
