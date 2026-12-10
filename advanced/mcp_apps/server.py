from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

RESOURCE_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")

REVIEW_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>Case Review · MCP App</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; margin: 16px; color: #1e293b; background: #f8fafc; }
    .card { background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 14px; margin-bottom: 12px; }
    .row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
    .badge { display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #e2e8f0; }
    .badge.ok { background: #dcfce7; color: #166534; }
    .badge.warn { background: #fef3c7; color: #92400e; }
    .badge.err { background: #fee2e2; color: #991b1b; }
    h2 { margin: 0 0 8px 0; font-size: 18px; }
    h3 { margin: 0 0 8px 0; font-size: 14px; color: #334155; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #e2e8f0; }
    select, button { padding: 6px 10px; border-radius: 6px; border: 1px solid #94a3b8; font-size: 13px; }
    button { background: #2563eb; color: #fff; border-color: #2563eb; cursor: pointer; }
    button:hover { background: #1d4ed8; }
    .muted { color: #64748b; font-size: 12px; }
  </style>
</head>
<body>
  <div class="card">
    <div class="row">
      <h2 id="title">Chờ dữ liệu case...</h2>
      <span id="status-badge" class="badge">-</span>
      <span id="confidence-badge" class="badge">-</span>
    </div>
    <p id="summary" class="muted"></p>
    <div class="row">
      <label for="reason-select">Lý do gắn cờ:</label>
      <select id="reason-select">
        <option value="NEEDS_HUMAN_REVIEW">NEEDS_HUMAN_REVIEW</option>
        <option value="HIGH_REFUND_AMOUNT">HIGH_REFUND_AMOUNT</option>
        <option value="DATA_CONFLICT_CHECK">DATA_CONFLICT_CHECK</option>
        <option value="UNLINKED_EVIDENCE">UNLINKED_EVIDENCE</option>
      </select>
      <button id="flag-btn" type="button">Gắn cờ case (flag_case)</button>
      <span id="flag-status" class="muted"></span>
    </div>
  </div>

  <div class="card">
    <h3>Hoàn tiền &amp; Bên chịu trách nhiệm</h3>
    <p id="finance-info">-</p>
    <p id="party-info">-</p>
    <p id="conflict-info" class="muted">-</p>
  </div>

  <div class="card">
    <h3>Evidence Refs (liên kết trace)</h3>
    <table>
      <thead><tr><th>Evidence Ref</th><th>Agent tiêu thụ</th></tr></thead>
      <tbody id="evidence-body"></tbody>
    </table>
  </div>

  <div class="card">
    <h3>Timeline Trace</h3>
    <table>
      <thead><tr><th>Actor</th><th>Event</th><th>Decision</th><th>Thời gian</th></tr></thead>
      <tbody id="timeline-body"></tbody>
    </table>
  </div>

  <script>
    let currentCaseId = null;
    let nextId = 1;
    const pending = new Map();

    function notifySize() {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/size-changed",
          params: { width: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight }
        }, "*");
      }
    }

    function sendRequest(method, params) {
      const id = nextId++;
      return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject });
        window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
      });
    }

    function clearEl(el) {
      while (el.firstChild) el.removeChild(el.firstChild);
    }

    function addCell(tr, text, cls) {
      const td = document.createElement("td");
      td.textContent = text;
      if (cls) td.className = cls;
      tr.appendChild(td);
    }

    function renderCase(data) {
      if (!data) return;
      currentCaseId = data.case_id || null;
      const a = data.assessment || {};
      document.getElementById("title").textContent = "Case " + (currentCaseId || "-");

      const sb = document.getElementById("status-badge");
      sb.textContent = (a.primary_issue || "-") + " · " + (a.case_status || "-");
      sb.className = "badge " + (a.case_status === "action_required" ? "warn" : (a.case_status === "no_action" ? "ok" : "err"));

      const cb = document.getElementById("confidence-badge");
      cb.textContent = "confidence: " + (a.confidence ?? "-");
      cb.className = "badge";

      const fin = data.financial_resolution || {};
      const lines = (fin.refund_lines || []).map(l => l.reason_code + ": " + l.amount_brl + " BRL (" + l.entity_id + ")").join("; ");
      document.getElementById("finance-info").textContent =
        "Hoàn tiền đề xuất: " + (fin.recommended_refund_brl ?? 0) + " BRL" + (lines ? " — " + lines : "");

      const parties = (data.responsible_parties || []).map(p => p.party_type + (p.party_id ? ":" + p.party_id : "")).join(", ");
      document.getElementById("party-info").textContent = "Bên chịu trách nhiệm: " + (parties || "-");

      const conflicts = (data.data_conflicts || []).map(c => c.field + " -> " + c.selected_source + " (" + c.resolution_code + ")").join("; ");
      document.getElementById("conflict-info").textContent = "Xung đột dữ liệu: " + (conflicts || "Không có");

      const evBody = document.getElementById("evidence-body");
      clearEl(evBody);
      for (const item of (data.evidence_refs || [])) {
        const tr = document.createElement("tr");
        addCell(tr, item.evidence_ref || "");
        addCell(tr, item.consumed_by || "không liên kết", item.consumed_by === "không liên kết" ? "badge err" : "");
        evBody.appendChild(tr);
      }

      const tlBody = document.getElementById("timeline-body");
      clearEl(tlBody);
      for (const ev of (data.timeline || [])) {
        const tr = document.createElement("tr");
        addCell(tr, ev.actor || "");
        addCell(tr, ev.event_type || "");
        addCell(tr, ev.decision_code || "-");
        addCell(tr, ev.occurred_at || "");
        tlBody.appendChild(tr);
      }
      notifySize();
    }

    window.addEventListener("message", (event) => {
      if (event.source !== window.parent) return;
      const msg = event.data;
      if (!msg || msg.jsonrpc !== "2.0") return;

      if (msg.id !== undefined && pending.has(msg.id)) {
        const { resolve, reject } = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.error) reject(msg.error);
        else resolve(msg.result);
        return;
      }

      if (msg.method === "ui/notifications/tool-input") {
        const cid = msg.params && msg.params.arguments && msg.params.arguments.case_id;
        if (cid) document.getElementById("summary").textContent = "Đang tải dữ liệu cho " + cid + "...";
      } else if (msg.method === "ui/notifications/tool-result") {
        document.getElementById("summary").textContent = "Dữ liệu chỉ đọc từ outputs/ và traces/.";
        renderCase(msg.params && msg.params.structuredContent);
      }
    });

    document.getElementById("flag-btn").addEventListener("click", async () => {
      if (!currentCaseId) return;
      const reason = document.getElementById("reason-select").value;
      const statusEl = document.getElementById("flag-status");
      statusEl.textContent = "Đang gắn cờ...";
      try {
        await sendRequest("tools/call", {
          name: "flag_case",
          arguments: { case_id: currentCaseId, reason_code: reason }
        });
        statusEl.textContent = "Đã gắn cờ: " + reason;
      } catch (err) {
        statusEl.textContent = "Lỗi: " + (err && err.message ? err.message : String(err));
      }
      notifySize();
    });

    (async () => {
      if (window.parent && window.parent !== window) {
        try {
          await sendRequest("ui/initialize", {
            protocolVersion: "2026-01-26",
            appCapabilities: {},
            appInfo: { name: "case-review-ui", version: "1.0.0" }
          });
          window.parent.postMessage({ jsonrpc: "2.0", method: "ui/notifications/initialized", params: {} }, "*");
          notifySize();
        } catch (e) {
          document.getElementById("summary").textContent = "Lỗi khởi tạo UI: " + String(e);
        }
      }
    })();
  </script>
</body>
</html>
"""


def _validate_case_id(case_id: str) -> str:
    if not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"Invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(f"Invalid reason_code: {reason_code!r}")
    return reason_code


def create_case_review_server(root: Path | None = None) -> MCPServer:
    """Create the read-only case-review MCP Apps server."""
    base = (root or Path.cwd()).resolve()
    outputs_dir = base / "outputs"
    traces_path = base / "traces" / "trace.jsonl"
    flags_path = base / "review" / "flags.jsonl"

    apps = Apps()
    apps.add_html_resource(
        RESOURCE_URI,
        REVIEW_HTML,
        name="case-review-ui",
        title="Case Review UI",
        description="Giao diện duyệt kết quả điều tra khiếu nại và gắn cờ case",
    )

    @apps.tool(resource_uri=RESOURCE_URI, name="review_case", title="Review Case")
    def review_case(case_id: str) -> CallToolResult:
        """Read case output and trace timeline for human operator review."""
        cid = _validate_case_id(case_id)
        out_file = (outputs_dir / f"{cid}.json").resolve()
        if out_file.parent != outputs_dir.resolve() or not out_file.exists():
            raise ValueError(f"Output not found for case_id: {cid}")

        output = json.loads(out_file.read_text(encoding="utf-8"))
        timeline: list[dict[str, Any]] = []
        consumed_by_ref: dict[str, str] = {}

        if traces_path.exists():
            for line in traces_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                ev = json.loads(line)
                if ev.get("case_id") != cid:
                    continue
                timeline.append(
                    {
                        "actor": ev.get("actor"),
                        "event_type": ev.get("event_type"),
                        "decision_code": ev.get("decision_code"),
                        "occurred_at": ev.get("occurred_at"),
                    }
                )
                if ev.get("event_type") == "tool_result_consumed":
                    actor = str(ev.get("actor") or "unknown")
                    for ref in ev.get("evidence_refs") or []:
                        consumed_by_ref.setdefault(str(ref), actor)

        evidence_summary = [
            {
                "evidence_ref": ref,
                "consumed_by": consumed_by_ref.get(ref, "không liên kết"),
            }
            for ref in output.get("evidence_refs", [])
        ]

        structured = {
            "case_id": cid,
            "assessment": output.get("assessment", {}),
            "financial_resolution": output.get("financial_resolution", {}),
            "responsible_parties": output.get("root_cause_analysis", {}).get(
                "responsible_parties", []
            ),
            "data_conflicts": output.get("data_conflicts", []),
            "timeline": timeline,
            "evidence_refs": evidence_summary,
        }

        assessment = structured["assessment"]
        fin = structured["financial_resolution"]
        text_summary = (
            f"Case {cid}: primary_issue={assessment.get('primary_issue')}, "
            f"status={assessment.get('case_status')}, "
            f"confidence={assessment.get('confidence')}, "
            f"refund={fin.get('recommended_refund_brl', 0)} BRL, "
            f"evidence_refs={len(evidence_summary)}, trace_events={len(timeline)}"
        )
        return CallToolResult(
            content=[TextContent(type="text", text=text_summary)],
            structured_content=structured,
        )

    @apps.tool(
        resource_uri=RESOURCE_URI,
        visibility=["app"],
        name="flag_case",
        title="Flag Case",
    )
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        """Idempotently flag a case for human review in review/flags.jsonl."""
        cid = _validate_case_id(case_id)
        reason = _validate_reason_code(reason_code)

        flags_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[dict[str, Any]] = []
        if flags_path.exists():
            for line in flags_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    existing.append(json.loads(line))

        already = any(
            row.get("case_id") == cid and row.get("reason_code") == reason for row in existing
        )
        if not already:
            record = {
                "case_id": cid,
                "reason_code": reason,
                "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }
            with flags_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=f"{'Already flagged' if already else 'Flagged'} {cid} ({reason})",
                )
            ],
            structured_content={"case_id": cid, "reason_code": reason, "duplicate": already},
        )

    server = MCPServer("case-review", extensions=[apps])

    @server.tool(name="list_cases", title="List Cases")
    def list_cases() -> list[dict[str, Any]]:
        """List available output cases for operator review."""
        if not outputs_dir.exists():
            return []
        rows = []
        for path in sorted(outputs_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            assessment = data.get("assessment", {})
            rows.append(
                {
                    "case_id": data.get("case_id", path.stem),
                    "primary_issue": assessment.get("primary_issue"),
                    "case_status": assessment.get("case_status"),
                    "confidence": assessment.get("confidence"),
                    "recommended_refund_brl": data.get("financial_resolution", {}).get(
                        "recommended_refund_brl", 0.0
                    ),
                }
            )
        return rows

    @server.tool(name="list_flagged", title="List Flagged Cases")
    def list_flagged() -> list[dict[str, Any]]:
        """List all flagged cases recorded in review/flags.jsonl."""
        if not flags_path.exists():
            return []
        return [
            json.loads(line)
            for line in flags_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    return server


if __name__ == "__main__":
    create_case_review_server().run()
