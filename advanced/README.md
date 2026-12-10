# Bonus Day 24 · MCP Apps & AG-UI

Thư mục này chứa hai phần mở rộng nâng cao cho bài lab Day 24:

## 1. MCP Apps (`advanced/mcp_apps/`)

- **Server MCP**: `advanced/mcp_apps/server.py` (`case-review`, chỉ đọc `outputs/` và `traces/trace.jsonl`, không gọi Evidence Gateway).
  - Tool `review_case(case_id)` gắn với `ui://case-review/review.html`.
  - Tool `flag_case(case_id, reason_code)` với `visibility=["app"]`, ghi idempotent vào `review/flags.jsonl`.
  - Tool `list_cases()` và `list_flagged()` cho model/host.
- **Host Demo UI**: `advanced/mcp_apps/host_demo.py` (cổng `8011`).

Chạy demo:

```powershell
.\.venv\Scripts\python.exe -m advanced.mcp_apps.host_demo
# Mở http://127.0.0.1:8011
```

## 2. AG-UI (`advanced/ag_ui/`)

- **Server SSE**: `advanced/ag_ui/server.py` (cổng `8012`), bọc `solve_case()` bằng `ObservingGateway` và `ObservingTrace` (ghi trace riêng vào `traces/agui-trace.jsonl`).
- **Frontend**: Trang HTML/JS tự chứa (hai khung **Timeline điều tra** + **Chat**), parse SSE bằng `fetch` `ReadableStream` và áp dụng JSON Patch.

Chạy demo (cần bật `day24 mock-server` ở terminal riêng, có thể kèm `--fault-rate 0.05`):

```powershell
.\.venv\Scripts\day24.exe mock-server --fault-rate 0.05
.\.venv\Scripts\python.exe -m advanced.ag_ui.server
# Mở http://127.0.0.1:8012
```

## 3. Chạy kiểm thử

```powershell
.\.venv\Scripts\pytest.exe advanced/mcp_apps/test_mcp_apps.py advanced/ag_ui/test_ag_ui.py -v
```
