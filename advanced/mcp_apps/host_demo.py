from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from advanced.mcp_apps.server import RESOURCE_URI, create_case_review_server

HOST_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <title>MCP Apps Host Demo · Case Review</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; margin: 20px; background: #f1f5f9; color: #0f172a; }
    .toolbar { display: flex; gap: 10px; align-items: center; margin-bottom: 14px; background: #fff; padding: 12px 16px; border-radius: 10px; border: 1px solid #cbd5e1; }
    select, button { padding: 7px 12px; border-radius: 6px; border: 1px solid #94a3b8; font-size: 14px; }
    button { background: #0f172a; color: #fff; border-color: #0f172a; cursor: pointer; }
    iframe { width: 100%; height: 640px; border: 1px solid #cbd5e1; border-radius: 10px; background: #fff; }
    .log { margin-top: 12px; font-size: 12px; color: #475569; background: #fff; padding: 10px 14px; border-radius: 8px; border: 1px solid #e2e8f0; }
  </style>
</head>
<body>
  <div class="toolbar">
    <strong>MCP Apps Host</strong>
    <select id="case-select"></select>
    <button id="load-btn" type="button">Mở review_case</button>
    <span id="flagged-info"></span>
  </div>
  <iframe id="app-frame" sandbox="allow-scripts"></iframe>
  <div class="log" id="host-log">Sẵn sàng.</div>

  <script>
    const frame = document.getElementById("app-frame");
    const logEl = document.getElementById("host-log");
    let currentToolResult = null;
    let uiReady = false;

    function setLog(msg) { logEl.textContent = msg; }

    async function refreshCases() {
      const res = await fetch("/api/cases");
      const data = await res.json();
      const sel = document.getElementById("case-select");
      sel.textContent = "";
      for (const c of data.cases.slice(0, 30)) {
        const opt = document.createElement("option");
        opt.value = c.case_id;
        opt.textContent = c.case_id + " (" + c.primary_issue + ")";
        sel.appendChild(opt);
      }
      const fl = await fetch("/api/flagged");
      const fd = await fl.json();
      document.getElementById("flagged-info").textContent = "Đã gắn cờ: " + fd.flagged.length + " case";
    }

    async function openCase(caseId) {
      setLog("Gọi MCP tool review_case(" + caseId + ")...");
      const res = await fetch("/api/review?case_id=" + encodeURIComponent(caseId));
      currentToolResult = await res.json();
      if (!frame.src) {
        frame.src = "/ui";
      } else if (uiReady) {
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-input",
          params: { arguments: { case_id: caseId } }
        }, "*");
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-result",
          params: currentToolResult
        }, "*");
      }
    }

    window.addEventListener("message", async (event) => {
      if (event.source !== frame.contentWindow) return;
      const msg = event.data;
      if (!msg || msg.jsonrpc !== "2.0") return;

      if (msg.method === "ui/initialize") {
        frame.contentWindow.postMessage({
          jsonrpc: "2.0",
          id: msg.id,
          result: { protocolVersion: "2026-01-26", hostCapabilities: {}, hostInfo: { name: "day24-host", version: "1.0.0" } }
        }, "*");
      } else if (msg.method === "ui/notifications/initialized") {
        uiReady = true;
        if (currentToolResult) {
          frame.contentWindow.postMessage({
            jsonrpc: "2.0",
            method: "ui/notifications/tool-result",
            params: currentToolResult
          }, "*");
        }
      } else if (msg.method === "tools/call") {
        const { name, arguments: args } = msg.params || {};
        const r = await fetch("/api/call", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name, arguments: args })
        });
        const data = await r.json();
        frame.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: data }, "*");
        setLog("UI đã gọi tool " + name + " -> " + JSON.stringify(data.structuredContent));
        refreshCases();
      } else if (msg.method === "ui/notifications/size-changed") {
        if (msg.params && msg.params.height) {
          frame.style.height = Math.max(420, msg.params.height + 24) + "px";
        }
      }
    });

    document.getElementById("load-btn").addEventListener("click", () => {
      const cid = document.getElementById("case-select").value;
      if (cid) openCase(cid);
    });

    const _keepAlive = setInterval(() => {}, 100);
    refreshCases().then(() => {
      const cid = document.getElementById("case-select").value;
      if (cid) openCase(cid).finally(() => setTimeout(() => clearInterval(_keepAlive), 1000));
      else clearInterval(_keepAlive);
    });
  </script>
</body>
</html>
"""


def create_host_app(root: Path | None = None) -> Starlette:
    mcp_server = create_case_review_server(root)

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML)

    async def ui_resource(_: Request) -> HTMLResponse:
        async with Client(mcp_server) as client:
            res = await client.read_resource(RESOURCE_URI)
            return HTMLResponse(res.contents[0].text)

    async def api_cases(_: Request) -> JSONResponse:
        async with Client(mcp_server) as client:
            res = await client.call_tool("list_cases", {})
            cases = [json.loads(c.text) for c in res.content if hasattr(c, "text")]
            if len(cases) == 1 and isinstance(cases[0], list):
                cases = cases[0]
            return JSONResponse({"cases": cases})

    async def api_flagged(_: Request) -> JSONResponse:
        async with Client(mcp_server) as client:
            res = await client.call_tool("list_flagged", {})
            flagged = [json.loads(c.text) for c in res.content if hasattr(c, "text")]
            if len(flagged) == 1 and isinstance(flagged[0], list):
                flagged = flagged[0]
            return JSONResponse({"flagged": flagged})

    async def api_review(request: Request) -> JSONResponse:
        cid = request.query_params.get("case_id", "")
        async with Client(mcp_server) as client:
            res = await client.call_tool("review_case", {"case_id": cid})
            return JSONResponse(
                {
                    "content": [{"type": "text", "text": c.text} for c in res.content],
                    "structuredContent": res.structured_content,
                }
            )

    async def api_call(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        async with Client(mcp_server) as client:
            res = await client.call_tool(body["name"], body.get("arguments", {}))
            return JSONResponse(
                {
                    "content": [{"type": "text", "text": c.text} for c in res.content],
                    "structuredContent": res.structured_content,
                }
            )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/ui", ui_resource),
            Route("/api/cases", api_cases),
            Route("/api/flagged", api_flagged),
            Route("/api/review", api_review),
            Route("/api/call", api_call, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    uvicorn.run(create_host_app(), host="127.0.0.1", port=8011)
