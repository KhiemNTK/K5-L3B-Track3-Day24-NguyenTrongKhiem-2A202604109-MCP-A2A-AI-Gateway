from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _parse_date(value: str | None) -> date | None:
    dt = _parse_dt(value)
    return dt.date() if dt is not None else None


def _classify_intent(message: str) -> str:
    msg = message.lower()
    if "refund" in msg and ("haven't received" in msg or "where is" in msg):
        return "refund_check"
    if "canceled" in msg or "out of stock" in msg or "unavailable" in msg:
        return "canceled_or_unavailable"
    if "late" in msg or "promised date" in msg or "never received" in msg:
        return "delivery"
    if any(
        kw in msg
        for kw in (
            "double charge",
            "twice",
            "more than one charge",
            "more than the price",
            "does not match",
            "payment",
            "never heard back",
        )
    ):
        return "payment"
    return "unknown"


class _TraceHelper:
    def __init__(self, trace: TraceWriter, case_id: str) -> None:
        self.trace = trace
        self.case_id = case_id
        self.consumed_refs: list[str] = []
        self._seen_refs: set[str] = set()

    def assign(self, target: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="task_assigned",
            actor="coordinator",
            target=target,
            decision_code=decision_code,
        )

    def consume(self, actor: str, tool_name: str, evidence: dict[str, Any]) -> dict[str, Any]:
        ref = evidence["evidence_ref"]
        if ref not in self._seen_refs:
            self._seen_refs.add(ref)
            self.consumed_refs.append(ref)
        self.trace.emit(
            case_id=self.case_id,
            event_type="tool_result_consumed",
            actor=actor,
            tool_name=tool_name,
            evidence_refs=[ref],
        )
        return evidence["data"]

    def handoff(self, actor: str, decision_code: str) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="handoff",
            actor=actor,
            target="coordinator",
            decision_code=decision_code,
        )

    def policy_decided(self, decision_code: str, evidence: dict[str, Any]) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=decision_code,
            evidence_refs=[evidence["evidence_ref"]],
        )

    def verification(self, decision_code: str, refs: list[str]) -> None:
        self.trace.emit(
            case_id=self.case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=decision_code,
            evidence_refs=refs[:30],
        )


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str],
    item_ids: list[str],
    seller_ids: list[str],
    payment_references: list[str],
    shipment_ids: list[str],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(confidence, 4),
        },
        "affected_entities": {
            "order_ids": list(dict.fromkeys(order_ids))[:20],
            "item_ids": list(dict.fromkeys(item_ids))[:20],
            "seller_ids": list(dict.fromkeys(seller_ids))[:20],
            "payment_references": list(dict.fromkeys(payment_references))[:20],
            "shipment_ids": list(dict.fromkeys(shipment_ids))[:20],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties[:5],
        },
        "evidence_refs": list(dict.fromkeys(evidence_refs))[:30],
        "data_conflicts": data_conflicts[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(recommended_refund_brl, 2),
            "refund_lines": refund_lines[:10],
        },
        "resolution_actions": list(dict.fromkeys(resolution_actions))[:8],
    }


def _verify_output(output: dict[str, Any], consumed_refs: list[str]) -> tuple[dict[str, Any], str]:
    """Verify cross-field invariants; downgrade rather than fabricate if any check fails."""
    consumed_set = set(consumed_refs)
    refs = output["evidence_refs"]
    assessment = output["assessment"]
    fin = output["financial_resolution"]
    actions = output["resolution_actions"]

    lines_sum = round(sum(float(line["amount_brl"]) for line in fin["refund_lines"]), 2)
    rec_refund = round(float(fin["recommended_refund_brl"]), 2)

    valid = True
    reason = "PASS"

    if abs(lines_sum - rec_refund) > 0.01:
        valid = False
        reason = "DOWNGRADED_REFUND_SUM_MISMATCH"
    elif assessment["case_status"] == "no_action" and (rec_refund > 0 or fin["refund_lines"]):
        valid = False
        reason = "DOWNGRADED_NO_ACTION_WITH_REFUND"
    elif assessment["case_status"] == "action_required" and not actions:
        valid = False
        reason = "DOWNGRADED_ACTION_REQUIRED_WITHOUT_ACTIONS"
    elif any(r not in consumed_set for r in refs):
        valid = False
        reason = "DOWNGRADED_UNCONSUMED_EVIDENCE_REF"
    elif not (0.0 <= float(assessment["confidence"]) <= 1.0):
        valid = False
        reason = "DOWNGRADED_INVALID_CONFIDENCE"
    elif assessment["primary_issue"] == "insufficient_evidence" and (
        rec_refund > 0 or float(assessment["confidence"]) > 0.4
    ):
        valid = False
        reason = "DOWNGRADED_INSUFFICIENT_EVIDENCE_INVARIANT"

    if valid:
        return output, "PASS"

    downgraded = _build_output(
        case_id=output["case_id"],
        primary_issue="insufficient_evidence",
        case_status="needs_investigation",
        confidence=0.25,
        order_ids=output["affected_entities"]["order_ids"],
        item_ids=output["affected_entities"]["item_ids"],
        seller_ids=output["affected_entities"]["seller_ids"],
        payment_references=output["affected_entities"]["payment_references"],
        shipment_ids=output["affected_entities"]["shipment_ids"],
        cause_code=reason,
        responsible_parties=[{"party_type": "unknown", "party_id": None}],
        evidence_refs=[r for r in refs if r in consumed_set] or consumed_refs,
        data_conflicts=output["data_conflicts"],
        recommended_refund_brl=0.0,
        refund_lines=[],
        resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
    )
    return downgraded, reason


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent L3A complaint investigation workflow via MCP Evidence Gateway."""
    cid = case["case_id"]
    order_ids_in = case.get("referenced_order_ids") or []
    th = _TraceHelper(trace, cid)

    if not order_ids_in:
        output = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="MISSING_ORDER_REFERENCE",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["REQUEST_ORDER_ID"],
        )
        verified, code = _verify_output(output, th.consumed_refs)
        th.verification(code, verified["evidence_refs"])
        return verified

    order_id = order_ids_in[0]
    intent = _classify_intent(case.get("customer_message", ""))

    # 1. Order Agent
    th.assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    order_data = th.consume("order-agent", "get_order", order_ev)
    if not order_data.get("found", True):
        th.handoff("order-agent", "ORDER_NOT_FOUND")
        output = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        verified, code = _verify_output(output, th.consumed_refs)
        th.verification(code, verified["evidence_refs"])
        return verified

    order_status = str(order_data.get("order_status", "")).lower()
    th.handoff("order-agent", f"ORDER_FOUND_{order_status.upper() or 'UNKNOWN'}")

    # Helper to fetch items on demand
    async def fetch_items() -> tuple[list[dict[str, Any]], list[str], list[str]]:
        th.assign("order-agent", "LOOKUP_ORDER_ITEMS")
        items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
        items_data = th.consume("order-agent", "get_order_items", items_ev)
        items = items_data.get("items") or []
        i_ids = [str(it["item_id"]) for it in items if it.get("item_id")]
        s_ids = [str(it["seller_id"]) for it in items if it.get("seller_id")]
        th.handoff("order-agent", "ITEMS_FOUND" if items else "ITEMS_EMPTY")
        return items, i_ids, s_ids

    # Helper to fetch policy
    async def fetch_policy(topic: str, decision_code: str) -> dict[str, Any]:
        th.assign("policy-agent", f"CHECK_POLICY_{topic.upper()}")
        pol_ev = await gateway.call("get_policy", case_id=cid, topic=topic)
        pol_data = th.consume("policy-agent", "get_policy", pol_ev)
        th.policy_decided(decision_code, pol_ev)
        th.handoff("policy-agent", decision_code)
        return pol_data

    # 2. Refund check branch (when customer asks about refund status)
    if intent == "refund_check":
        th.assign("refund-agent", "CHECK_REFUNDS")
        ref_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
        ref_data = th.consume("refund-agent", "get_refunds", ref_ev)
        refunds = ref_data.get("refunds") or []
        if refunds:
            th.handoff("refund-agent", "REFUNDS_FOUND")
            await fetch_policy("refund_sla", "APPLY_REFUND_SLA_POLICY")
            failed = [r for r in refunds if str(r.get("status", "")).lower() == "failed"]
            pending = [r for r in refunds if str(r.get("status", "")).lower() == "pending"]
            if failed:
                total_failed = round(sum(float(r["amount"]) for r in failed), 2)
                lines = [
                    {
                        "reason_code": "REFUND_FAILED_REISSUE",
                        "amount_brl": round(float(r["amount"]), 2),
                        "entity_id": str(r["refund_id"]),
                    }
                    for r in failed
                ]
                pay_refs = [
                    str(r["payment_reference"]) for r in failed if r.get("payment_reference")
                ]
                output = _build_output(
                    case_id=cid,
                    primary_issue="refund_failed",
                    case_status="action_required",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=[],
                    seller_ids=[],
                    payment_references=pay_refs,
                    shipment_ids=[],
                    cause_code="PAYMENT_PROVIDER_REFUND_FAILED",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=th.consumed_refs,
                    data_conflicts=[],
                    recommended_refund_brl=total_failed,
                    refund_lines=lines,
                    resolution_actions=["REISSUE_REFUND", "NOTIFY_CUSTOMER"],
                )
                verified, code = _verify_output(output, th.consumed_refs)
                th.verification(code, verified["evidence_refs"])
                return verified
            if pending:
                pay_refs = [
                    str(r["payment_reference"]) for r in pending if r.get("payment_reference")
                ]
                output = _build_output(
                    case_id=cid,
                    primary_issue="refund_pending",
                    case_status="no_action",
                    confidence=0.95,
                    order_ids=[order_id],
                    item_ids=[],
                    seller_ids=[],
                    payment_references=pay_refs,
                    shipment_ids=[],
                    cause_code="REFUND_WITHIN_PROCESSING_SLA",
                    responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
                    evidence_refs=th.consumed_refs,
                    data_conflicts=[],
                    recommended_refund_brl=0.0,
                    refund_lines=[],
                    resolution_actions=["INFORM_CUSTOMER_OF_SLA"],
                )
                verified, code = _verify_output(output, th.consumed_refs)
                th.verification(code, verified["evidence_refs"])
                return verified
        else:
            th.handoff("refund-agent", "NO_REFUNDS_RECORDED")

    # 3. Canceled or unavailable order branch
    if order_status in ("canceled", "unavailable"):
        item_ids: list[str] = []
        seller_ids: list[str] = []
        if order_status == "unavailable":
            _, item_ids, seller_ids = await fetch_items()

        th.assign("payment-agent", "CHECK_PAYMENTS_FOR_CANCELED_OR_UNAVAILABLE")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        pay_data = th.consume("payment-agent", "get_payments", pay_ev)
        payments = pay_data.get("payments") or []
        captured = [p for p in payments if str(p.get("status", "captured")).lower() == "captured"]
        total_captured = round(sum(float(p["payment_value"]) for p in captured), 2)
        pay_refs = [str(p["payment_reference"]) for p in captured if p.get("payment_reference")]
        handoff_code = "CAPTURED_PAYMENTS_FOUND" if total_captured > 0 else "NO_CAPTURED_PAYMENT"
        th.handoff("payment-agent", handoff_code)

        if total_captured > 0:
            await fetch_policy("refund", "APPLY_REFUND_POLICY")
            is_unavail = order_status == "unavailable"
            primary_issue = "unavailable_order_paid" if is_unavail else "canceled_order_paid"
            cause = "UNAVAILABLE_ORDER_CAPTURED" if is_unavail else "CANCELED_ORDER_CAPTURED"
            if is_unavail and seller_ids:
                parties = [{"party_type": "seller", "party_id": seller_ids[0]}]
            else:
                parties = [{"party_type": "platform", "party_id": None}]

            output = _build_output(
                case_id=cid,
                primary_issue=primary_issue,
                case_status="action_required",
                confidence=0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=pay_refs,
                shipment_ids=[],
                cause_code=cause,
                responsible_parties=parties,
                evidence_refs=th.consumed_refs,
                data_conflicts=[],
                recommended_refund_brl=total_captured,
                refund_lines=[
                    {
                        "reason_code": cause,
                        "amount_brl": total_captured,
                        "entity_id": order_id,
                    }
                ],
                resolution_actions=["ISSUE_FULL_REFUND", "NOTIFY_CUSTOMER"],
            )
            verified, code = _verify_output(output, th.consumed_refs)
            th.verification(code, verified["evidence_refs"])
            return verified

        output = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.9,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=[],
            shipment_ids=[],
            cause_code="NO_CAPTURED_PAYMENT_FOUND",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_NO_CHARGE"],
        )
        verified, code = _verify_output(output, th.consumed_refs)
        th.verification(code, verified["evidence_refs"])
        return verified

    # 4. Delivery branch
    if intent == "delivery":
        items, item_ids, seller_ids = await fetch_items()
        th.assign("shipment-agent", "CHECK_SHIPMENT")
        ship_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
        ship_data = th.consume("shipment-agent", "get_shipment", ship_ev)

        if not ship_data.get("found", True):
            th.handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
            output = _build_output(
                case_id=cid,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.25,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=[],
                shipment_ids=[],
                cause_code="SHIPMENT_NOT_FOUND",
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=th.consumed_refs,
                data_conflicts=[],
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            verified, code = _verify_output(output, th.consumed_refs)
            th.verification(code, verified["evidence_refs"])
            return verified

        shipment_id = str(ship_data["shipment_id"]) if ship_data.get("shipment_id") else None
        ship_ids = [shipment_id] if shipment_id else []
        th.handoff("shipment-agent", "SHIPMENT_FOUND")

        order_deliv = order_data.get("order_delivered_customer_date")
        ship_deliv = ship_data.get("delivered_at")
        data_conflicts: list[dict[str, Any]] = []
        if order_deliv and ship_deliv and str(order_deliv).strip() != str(ship_deliv).strip():
            await fetch_policy("data_sources", "RESOLVE_DELIVERY_DATE_CONFLICT")
            data_conflicts.append(
                {
                    "field": "delivered_at",
                    "sources": ["order", "shipment"],
                    "selected_source": "shipment",
                    "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
                }
            )
        auth_delivered_at = ship_deliv or order_deliv
        delivered_date = _parse_date(auth_delivered_at)
        estimated_raw = (
            ship_data.get("estimated_delivery_date")
            or order_data.get("order_estimated_delivery_date")
        )
        estimated_date = _parse_date(estimated_raw)

        await fetch_policy("late_delivery", "APPLY_LATE_DELIVERY_POLICY")

        if delivered_date is None or estimated_date is None:
            output = _build_output(
                case_id=cid,
                primary_issue="insufficient_evidence",
                case_status="needs_investigation",
                confidence=0.25,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=[],
                shipment_ids=ship_ids,
                cause_code="MISSING_DELIVERY_DATES",
                responsible_parties=[{"party_type": "unknown", "party_id": None}],
                evidence_refs=th.consumed_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            )
            verified, code = _verify_output(output, th.consumed_refs)
            th.verification(code, verified["evidence_refs"])
            return verified

        if delivered_date <= estimated_date:
            output = _build_output(
                case_id=cid,
                primary_issue="unsupported_claim",
                case_status="no_action",
                confidence=0.92 if data_conflicts else 0.95,
                order_ids=[order_id],
                item_ids=item_ids,
                seller_ids=seller_ids,
                payment_references=[],
                shipment_ids=ship_ids,
                cause_code="DELIVERED_ON_OR_BEFORE_ESTIMATE",
                responsible_parties=[{"party_type": "customer", "party_id": None}],
                evidence_refs=th.consumed_refs,
                data_conflicts=data_conflicts,
                recommended_refund_brl=0.0,
                refund_lines=[],
                resolution_actions=["INFORM_CUSTOMER_DELIVERED_ON_TIME"],
            )
            verified, code = _verify_output(output, th.consumed_refs)
            th.verification(code, verified["evidence_refs"])
            return verified

        # Late delivery: compare handed_to_carrier_at vs latest shipping_limit_date (full timestamp)
        total_freight = round(sum(float(it.get("freight_value", 0.0)) for it in items), 2)
        handed_at = _parse_dt(ship_data.get("handed_to_carrier_at"))
        limit_pairs = [
            (_parse_dt(it.get("shipping_limit_date")), str(it.get("seller_id", "")))
            for it in items
            if it.get("shipping_limit_date")
        ]
        limit_pairs = [(dt, sid) for dt, sid in limit_pairs if dt is not None]
        if limit_pairs:
            latest_limit, responsible_seller = max(limit_pairs, key=lambda pair: pair[0])
        else:
            latest_limit = _parse_dt(ship_data.get("shipping_limit_date"))
            responsible_seller = seller_ids[0] if seller_ids else None

        if handed_at is not None and latest_limit is not None and handed_at > latest_limit:
            primary_issue = "late_delivery_seller"
            cause_code = "SELLER_HANDED_OVER_LATE"
            parties = [{"party_type": "seller", "party_id": responsible_seller}]
        else:
            primary_issue = "late_delivery_logistics"
            cause_code = "LOGISTICS_CARRIER_DELAY"
            carrier_id = str(ship_data["carrier_id"]) if ship_data.get("carrier_id") else None
            parties = [{"party_type": "logistics_provider", "party_id": carrier_id}]

        output = _build_output(
            case_id=cid,
            primary_issue=primary_issue,
            case_status="action_required",
            confidence=0.92 if data_conflicts else 0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=[],
            shipment_ids=ship_ids,
            cause_code=cause_code,
            responsible_parties=parties,
            evidence_refs=th.consumed_refs,
            data_conflicts=data_conflicts,
            recommended_refund_brl=total_freight,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": total_freight,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_FREIGHT", "NOTIFY_CUSTOMER"],
        )
        verified, code = _verify_output(output, th.consumed_refs)
        th.verification(code, verified["evidence_refs"])
        return verified

    # 5. Payment branch (default for payment/unknown intents on non-canceled orders)
    items, item_ids, seller_ids = await fetch_items()
    th.assign("payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
    pay_data = th.consume("payment-agent", "get_payments", pay_ev)

    if not pay_data.get("found", True):
        th.handoff("payment-agent", "PAYMENTS_NOT_FOUND")
        output = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=[],
            shipment_ids=[],
            cause_code="PAYMENTS_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        verified, code = _verify_output(output, th.consumed_refs)
        th.verification(code, verified["evidence_refs"])
        return verified

    payments = pay_data.get("payments") or []
    captured = [p for p in payments if str(p.get("status", "captured")).lower() == "captured"]
    pay_refs = [str(p["payment_reference"]) for p in captured if p.get("payment_reference")]
    th.handoff("payment-agent", "PAYMENTS_ANALYZED")

    expected_total = round(
        sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items), 2
    )
    captured_total = round(sum(float(p["payment_value"]) for p in captured), 2)

    # Detect duplicate captures: same authorization_id and same amount
    groups: dict[tuple[str, float], list[dict[str, Any]]] = defaultdict(list)
    for p in captured:
        auth_id = str(p.get("authorization_id") or "")
        if auth_id:
            groups[(auth_id, round(float(p["payment_value"]), 2))].append(p)

    duplicates = [p for grp in groups.values() if len(grp) > 1 for p in grp[1:]]
    await fetch_policy("payments", "APPLY_PAYMENTS_POLICY")

    if duplicates:
        dup_total = round(sum(float(p["payment_value"]) for p in duplicates), 2)
        lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": round(float(p["payment_value"]), 2),
                "entity_id": str(p["payment_reference"]),
            }
            for p in duplicates
        ]
        output = _build_output(
            case_id=cid,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="DUPLICATE_AUTHORIZATION_CAPTURE",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=dup_total,
            refund_lines=lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
        )
    elif captured_total > expected_total + 0.01:
        diff = round(captured_total - expected_total, 2)
        output = _build_output(
            case_id=cid,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="OVERCHARGE_ABOVE_ORDER_TOTAL",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=diff,
            refund_lines=[
                {
                    "reason_code": "PAYMENT_OVERCHARGE_REFUND",
                    "amount_brl": diff,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"],
        )
    elif len(captured) > 1 and abs(captured_total - expected_total) <= 0.01:
        output = _build_output(
            case_id=cid,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="VALID_SPLIT_PAYMENT_MATCHES_TOTAL",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_VALID_SPLIT_PAYMENT"],
        )
    else:
        output = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.9,
            order_ids=[order_id],
            item_ids=item_ids,
            seller_ids=seller_ids,
            payment_references=pay_refs,
            shipment_ids=[],
            cause_code="PAYMENT_MATCHES_ORDER_TOTAL",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=th.consumed_refs,
            data_conflicts=[],
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_NO_OVERCHARGE"],
        )

    verified, code = _verify_output(output, th.consumed_refs)
    th.verification(code, verified["evidence_refs"])
    return verified
