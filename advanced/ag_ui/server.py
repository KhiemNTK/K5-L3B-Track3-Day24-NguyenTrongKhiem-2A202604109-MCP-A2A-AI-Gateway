from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

CASE_REF_RE = re.compile(r"\b([A-Z0-9][A-Z0-9_-]{2,63})\b")


class ObservingGateway:
    """Wrap ResilientGateway and emit AG-UI TOOL_CALL_* events without leaking full data."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        tc_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=tc_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=tc_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except Exception:
            self._queue.put_nowait(ToolCallEndEvent(tool_call_id=tc_id))
            raise
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=tc_id))
        summary = {
            "evidence_ref": evidence.get("evidence_ref"),
            "domain": evidence.get("domain"),
            "found": evidence.get("data", {}).get("found", True),
        }
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{tc_id}",
                tool_call_id=tc_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> Any:
        tc_id = f"tc_{uuid.uuid4().hex[:12]}"
        self._queue.put_nowait(
            ToolCallStartEvent(tool_call_id=tc_id, tool_call_name=tool_name)
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                tool_call_id=tc_id,
                delta=json.dumps({"case_id": case_id, **arguments}, ensure_ascii=False),
            )
        )
        outcome = await self._inner.try_call(tool_name, case_id=case_id, **arguments)
        self._queue.put_nowait(ToolCallEndEvent(tool_call_id=tc_id))
        if outcome.ok and outcome.evidence is not None:
            summary = {
                "evidence_ref": outcome.evidence.get("evidence_ref"),
                "domain": outcome.evidence.get("domain"),
                "found": outcome.evidence.get("data", {}).get("found", True),
            }
        else:
            summary = {"ok": False, "kind": str(outcome.kind)}
        self._queue.put_nowait(
            ToolCallResultEvent(
                message_id=f"msg_{tc_id}",
                tool_call_id=tc_id,
                content=json.dumps(summary, ensure_ascii=False),
                role="tool",
            )
        )
        return outcome


class ObservingTrace:
    """Wrap TraceWriter to record to traces/agui-trace.jsonl and emit STEP_* + STATE_DELTA."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[Any]) -> None:
        self._inner = inner
        self._queue = queue
        self._active_steps: dict[str, list[str]] = {}

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        etype = event.get("event_type")
        actor = str(event.get("actor") or "")
        target = str(event.get("target") or "")

        if etype == "task_assigned" and target:
            step_name = f"{target}:{event.get('decision_code') or 'TASK'}"
            self._active_steps.setdefault(target, []).append(step_name)
            self._queue.put_nowait(StepStartedEvent(step_name=step_name))
        elif etype == "handoff" and actor in self._active_steps and self._active_steps[actor]:
            step_name = self._active_steps[actor].pop()
            self._queue.put_nowait(StepFinishedEvent(step_name=step_name))

        timeline_item = {
            "event_type": etype,
            "actor": actor,
            "target": event.get("target"),
            "decision_code": event.get("decision_code"),
            "tool_name": event.get("tool_name"),
            "occurred_at": event.get("occurred_at"),
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_item}]
            )
        )
        return event


def answer_from_output(question: str, output: dict[str, Any]) -> str:
    """Answer follow-up chat questions strictly from the finalized case output."""
    q = question.lower()
    cid = output.get("case_id", "")
    assessment = output.get("assessment", {})
    fin = output.get("financial_resolution", {})
    parties = output.get("root_cause_analysis", {}).get("responsible_parties", [])
    refs = output.get("evidence_refs", [])
    conflicts = output.get("data_conflicts", [])

    if "bao nhiêu" in q or "hoàn" in q or "refund" in q or "tiền" in q:
        lines = fin.get("refund_lines", [])
        detail = ", ".join(
            f"{ln.get('reason_code')}: {ln.get('amount_brl')} BRL ({ln.get('entity_id')})"
            for ln in lines
        )
        return (
            f"Case {cid} đề xuất hoàn {fin.get('recommended_refund_brl', 0.0)} "
            f"{fin.get('currency', 'BRL')}"
            + (f" ({detail})." if detail else " (không có khoản hoàn).")
        )
    if "ai" in q or "chịu trách nhiệm" in q or "responsible" in q or "bên nào" in q:
        p_text = ", ".join(
            f"{p.get('party_type')}" + (f" ({p.get('party_id')})" if p.get("party_id") else "")
            for p in parties
        )
        return f"Bên chịu trách nhiệm cho case {cid}: {p_text or 'unknown'}."
    if "bằng chứng" in q or "evidence" in q or "ref" in q:
        return f"Các evidence_ref của case {cid} ({len(refs)}): {', '.join(refs)}."
    if "xung đột" in q or "conflict" in q:
        if not conflicts:
            return f"Case {cid} không ghi nhận xung đột nguồn dữ liệu."
        c_text = "; ".join(
            f"{c.get('field')} -> chọn {c.get('selected_source')} ({c.get('resolution_code')})"
            for c in conflicts
        )
        return f"Xung đột dữ liệu của case {cid}: {c_text}."
    return (
        f"Tóm tắt case {cid}: primary_issue={assessment.get('primary_issue')}, "
        f"status={assessment.get('case_status')}, confidence={assessment.get('confidence')}, "
        f"hoàn tiền={fin.get('recommended_refund_brl', 0.0)} BRL."
    )


def _extract_case_id(text: str, valid_ids: set[str]) -> str | None:
    for match in CASE_REF_RE.findall(text.upper()):
        if match in valid_ids and CASE_ID_PATTERN.fullmatch(match):
            return match
    return None


AGUI_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>AG-UI · Live Case Investigation</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 20px; background: #f8fafc; color: #0f172a; }
    h1 { font-size: 20px; margin: 0 0 12px 0; }
    .grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 16px; }
    .panel { background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 14px; display: flex; flex-direction: column; min-height: 520px; }
    .controls { display: flex; gap: 8px; margin-bottom: 12px; }
    select, input, button { padding: 8px 10px; border: 1px solid #94a3b8; border-radius: 6px; font-size: 14px; }
    button { background: #2563eb; color: #fff; border-color: #2563eb; cursor: pointer; }
    .list { flex: 1; overflow-y: auto; border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; background: #f8fafc; font-size: 13px; }
    .item { padding: 6px 8px; border-bottom: 1px solid #e2e8f0; }
    .msg { margin-bottom: 8px; padding: 8px 10px; border-radius: 8px; }
    .msg.user { background: #dbeafe; align-self: flex-end; }
    .msg.assistant { background: #e2e8f0; }
    .status { font-size: 12px; color: #475569; margin-bottom: 8px; }
  </style>
</head>
<body>
  <h1>AG-UI · Real-time Multi-Agent Timeline &amp; Chat</h1>
  <div class="grid">
    <div class="panel">
      <div class="controls">
        <select id="case-select"></select>
        <button id="run-btn" type="button">Điều tra Case</button>
      </div>
      <div class="status" id="run-status">Trạng thái: sẵn sàng</div>
      <div class="list" id="timeline"></div>
      <pre id="output-summary" style="font-size:12px; background:#f1f5f9; padding:8px; border-radius:6px; margin-top:10px; overflow:auto; max-height:140px;"></pre>
    </div>

    <div class="panel">
      <div class="status">Chat hỏi đáp dựa trên output đã điều tra</div>
      <div class="list" id="chat-log" style="display:flex; flex-direction:column;"></div>
      <div class="controls" style="margin-top:10px; margin-bottom:0;">
        <input id="chat-input" type="text" placeholder="Hỏi: hoàn bao nhiêu? ai chịu trách nhiệm? bằng chứng nào?" style="flex:1;" />
        <button id="send-btn" type="button">Gửi</button>
      </div>
    </div>
  </div>

  <script>
    const threadId = "thread_" + Math.random().toString(36).slice(2, 10);
    let appState = { status: "idle", timeline: [], output: null };
    const timelineEl = document.getElementById("timeline");
    const chatLogEl = document.getElementById("chat-log");
    const statusEl = document.getElementById("run-status");
    const outputEl = document.getElementById("output-summary");

    function applyPatch(doc, ops) {
      for (const op of ops) {
        if (op.op === "add" && op.path === "/timeline/-") {
          doc.timeline.push(op.value);
        } else if (op.op === "replace" && op.path === "/output") {
          doc.output = op.value;
        } else if (op.op === "replace" && op.path === "/status") {
          doc.status = op.value;
        }
      }
    }

    function addTimelineRow(text) {
      const div = document.createElement("div");
      div.className = "item";
      div.textContent = text;
      timelineEl.appendChild(div);
      timelineEl.scrollTop = timelineEl.scrollHeight;
    }

    function addChatMessage(role, text) {
      const div = document.createElement("div");
      div.className = "msg " + role;
      div.textContent = text;
      chatLogEl.appendChild(div);
      chatLogEl.scrollTop = chatLogEl.scrollHeight;
      return div;
    }

    async function streamRun(userText) {
      addChatMessage("user", userText);
      const runId = "run_" + Math.random().toString(36).slice(2, 10);
      const payload = {
        threadId,
        runId,
        state: appState,
        messages: [{ id: "m_" + Date.now(), role: "user", content: userText }],
        tools: [],
        context: [],
        forwardedProps: {}
      };
      const res = await fetch("/agent", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let activeMsgEl = null;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\\n\\n");
        buf = parts.pop() || "";
        for (const chunk of parts) {
          const line = chunk.split("\\n").find(l => l.startsWith("data: "));
          if (!line) continue;
          const ev = JSON.parse(line.slice(6));
          if (ev.type === "RUN_STARTED") {
            statusEl.textContent = "Trạng thái: đang chạy...";
          } else if (ev.type === "STATE_SNAPSHOT") {
            appState = ev.snapshot;
            timelineEl.textContent = "";
          } else if (ev.type === "STATE_DELTA") {
            applyPatch(appState, ev.delta || []);
            for (const op of (ev.delta || [])) {
              if (op.path === "/timeline/-") {
                const v = op.value;
                addTimelineRow("[" + v.actor + "] " + v.event_type + (v.decision_code ? " · " + v.decision_code : "") + (v.tool_name ? " · " + v.tool_name : ""));
              }
            }
            if (appState.output) {
              outputEl.textContent = JSON.stringify(appState.output.assessment, null, 2) + "\\nRefund: " + appState.output.financial_resolution.recommended_refund_brl + " BRL";
            }
          } else if (ev.type === "TOOL_CALL_START") {
            addTimelineRow("TOOL START: " + ev.toolCallName);
          } else if (ev.type === "TOOL_CALL_RESULT") {
            addTimelineRow("TOOL RESULT: " + ev.content);
          } else if (ev.type === "TEXT_MESSAGE_START") {
            activeMsgEl = addChatMessage("assistant", "");
          } else if (ev.type === "TEXT_MESSAGE_CONTENT" && activeMsgEl) {
            activeMsgEl.textContent += ev.delta;
          } else if (ev.type === "RUN_FINISHED") {
            statusEl.textContent = "Trạng thái: hoàn tất (" + appState.status + ")";
          } else if (ev.type === "RUN_ERROR") {
            statusEl.textContent = "Lỗi: " + ev.message;
            addChatMessage("assistant", "Lỗi: " + ev.message);
          }
        }
      }
    }

    fetch("/api/cases").then(r => r.json()).then(async d => {
      const sel = document.getElementById("case-select");
      for (const cid of d.case_ids.slice(0, 30)) {
        const opt = document.createElement("option");
        opt.value = cid;
        opt.textContent = cid;
        sel.appendChild(opt);
      }
      const demoCid = new URLSearchParams(window.location.search).get("demo");
      if (demoCid && d.case_ids.includes(demoCid)) {
        const _keepAlive = setInterval(() => {}, 100);
        sel.value = demoCid;
        try {
          await streamRun("Điều tra case " + demoCid);
          await streamRun("Hoàn bao nhiêu?");
        } finally {
          clearInterval(_keepAlive);
        }
      }
    });

    document.getElementById("run-btn").addEventListener("click", () => {
      const cid = document.getElementById("case-select").value;
      if (cid) streamRun("Điều tra case " + cid);
    });

    document.getElementById("send-btn").addEventListener("click", () => {
      const inp = document.getElementById("chat-input");
      const text = inp.value.trim();
      if (!text) return;
      inp.value = "";
      streamRun(text);
    });
  </script>
</body>
</html>
"""


def create_agui_app(
    root: Path | None = None,
    *,
    solver: Callable[..., Any] = solve_case,
    gateway_factory: Callable[[], Any] | None = None,
) -> Starlette:
    """Create the AG-UI Starlette application."""
    base = (root or Path.cwd()).resolve()
    settings = Settings.load(base)
    contracts = Contracts(base / "contracts" / "schemas")
    case_set = load_case_set(base)
    cases_by_id = case_set.cases
    thread_outputs: dict[str, dict[str, Any]] = {}
    encoder = EventEncoder()

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(AGUI_HTML)

    async def api_cases(_: Request) -> JSONResponse:
        return JSONResponse({"case_ids": case_set.case_ids})

    async def agent_endpoint(request: Request) -> StreamingResponse:
        raw_body = await request.json()
        run_input = RunAgentInput.model_validate(raw_body)
        thread_id = run_input.thread_id
        run_id = run_input.run_id
        last_msg = ""
        if run_input.messages:
            last_msg = str(run_input.messages[-1].content or "")

        async def event_stream() -> AsyncIterator[str]:
            yield encoder.encode(RunStartedEvent(thread_id=thread_id, run_id=run_id))

            req_case_id = _extract_case_id(last_msg, set(cases_by_id))
            if req_case_id is None and thread_id in thread_outputs:
                # Follow-up question answered strictly from stored output
                answer = answer_from_output(last_msg, thread_outputs[thread_id])
                msg_id = f"msg_{uuid.uuid4().hex[:12]}"
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=answer))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))
                return

            if req_case_id is None:
                yield encoder.encode(
                    RunErrorEvent(
                        message="Không tìm thấy case_id hợp lệ trong yêu cầu.",
                        code="INVALID_CASE_ID",
                    )
                )
                return

            case = cases_by_id[req_case_id]
            yield encoder.encode(
                StateSnapshotEvent(
                    snapshot={
                        "status": "running",
                        "case_id": req_case_id,
                        "timeline": [],
                        "output": None,
                    }
                )
            )

            queue: asyncio.Queue[Any] = asyncio.Queue()
            agui_trace_path = base / "traces" / "agui-trace.jsonl"
            trace_writer = TraceWriter(agui_trace_path, contracts)
            obs_trace = ObservingTrace(trace_writer, queue)

            async def run_investigation() -> dict[str, Any]:
                obs_trace.emit(case_id=req_case_id, event_type="case_received", actor="agui")
                if gateway_factory is not None:
                    async with gateway_factory() as gw:
                        obs_gw = ObservingGateway(gw, queue)
                        result = await solver(case, obs_gw, obs_trace)
                else:
                    async with connect_gateway(
                        settings.mcp_endpoint, settings.team_api_key, contracts
                    ) as gw:
                        obs_gw = ObservingGateway(gw, queue)
                        result = await solver(case, obs_gw, obs_trace)
                obs_trace.emit(case_id=req_case_id, event_type="case_finalized", actor="agui")
                return result

            task = asyncio.create_task(run_investigation())
            try:
                while not task.done():
                    try:
                        ev = await asyncio.wait_for(queue.get(), timeout=0.05)
                        yield encoder.encode(ev)
                    except TimeoutError:
                        continue

                while not queue.empty():
                    yield encoder.encode(queue.get_nowait())

                output = await task
                thread_outputs[thread_id] = output

                yield encoder.encode(
                    StateDeltaEvent(
                        delta=[
                            {"op": "replace", "path": "/output", "value": output},
                            {"op": "replace", "path": "/status", "value": "done"},
                        ]
                    )
                )

                summary = answer_from_output("summary", output)
                msg_id = f"msg_{uuid.uuid4().hex[:12]}"
                yield encoder.encode(TextMessageStartEvent(message_id=msg_id, role="assistant"))
                yield encoder.encode(TextMessageContentEvent(message_id=msg_id, delta=summary))
                yield encoder.encode(TextMessageEndEvent(message_id=msg_id))
                yield encoder.encode(RunFinishedEvent(thread_id=thread_id, run_id=run_id))
            except (GatewayError, Exception) as exc:
                yield encoder.encode(
                    RunErrorEvent(message=str(exc), code=type(exc).__name__)
                )
                return

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/cases", api_cases),
            Route("/agent", agent_endpoint, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    uvicorn.run(create_agui_app(), host="127.0.0.1", port=8012)
