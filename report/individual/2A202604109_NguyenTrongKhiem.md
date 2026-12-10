# Báo cáo Day 24 · Track 3 · Nguyễn Trọng Khiêm · 2A202604109

Fork: https://github.com/KhiemNTK/K5-L3B-Track3-Day24-NguyenTrongKhiem-2A202604109-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `4725be9`

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503 (`fault-rate=0`), mọi trong ~351 request đều thành công ngay lần gọi đầu tiên nên không kích hoạt retry và không có fallback. |
| `fault=0.05` | ~18 (15–22) | 0 | Với 351 request và xác suất lỗi `p=0.05`, kỳ vọng số lần retry ở vòng đầu là `351 * 0.05 ≈ 17.55` (cộng thêm ~0.9 lần ở vòng 2). Xác suất 1 request lỗi cả 3 lần liên tiếp (`RetryPolicy.max_attempts=3`) là `0.05^3 = 0.000125` (~0.044 case trên toàn bộ 351 request), nên retry che hết lỗi và `fallback_cases` dự kiến bằng 0. |
| `fault=0.2` | ~84 (75–95) | ~3 (2–4) | Với `p=0.2`, kỳ vọng số retry cho 351 request là `351 * (0.2 + 0.2^2) ≈ 84.2`. Xác suất một request fail cả 3 lần liên tiếp là `0.2^3 = 0.008`, tương ứng khoảng `351 * 0.008 ≈ 2.8` request bị văng `GatewayError(transient)` dẫn tới khoảng 2–4 `fallback_cases` (một case có thể dừng sớm ngay ở tool đầu tiên nếu tool đó fail hết retry). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở điều kiện `fault=0`: thực tế `retries=0`, `fallback_cases=0` — khớp 100% dự đoán.
- Ở điều kiện `fault=0.05`: thực tế `retries=17`, `fallback_cases=0` — khớp với khoảng dự đoán (`~18 (15–22)` retries và `0` fallback).
- Ở điều kiện `fault=0.2`: thực tế `fallback_cases=3` (`L3A_MOCK_039`, `L3A_MOCK_083`, `L3A_MOCK_089`) — khớp đúng dự đoán `~3 (2–4)`; tuy nhiên `retries=101` cao hơn nhẹ so với mức trung bình dự đoán (`~84 (75–95)`) và `requests=345` giảm 6 request so với mức 351 ở `fault=0`. Nguyên nhân của chênh lệch này gồm hai cơ chế: (1) tính ngẫu nhiên của phân phối nhị thức theo từng lần gọi khiến số lỗi thực tế rơi vào đuôi trên, và (2) khi một case bị dừng sớm do `GatewayError(transient)` ngay ở tool đầu hoặc giữa luồng (như `L3A_MOCK_089` fail ở `get_order`), case đó không gọi tiếp các tool sau (giảm `requests` từ 351 xuống 345), trong khi các request còn lại gặp lỗi 503 ở cả lần 1 và lần 2 làm tăng số lần retry tối đa lên 2 lần/request.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `40544f78030b` | 351 | 351 | 0 | 0 | 0 |
| `fault=0.05` | `40544f78030b` | 351 | 368 | 17 | 0 | 0 |
| `fault=0.2` | `40544f78030b` | 345 | 446 | 101 | 3 | 3 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Với `RetryPolicy(max_attempts=3)`, cơ chế retry che được toàn bộ lỗi ở điều kiện `fault=0.05` (`retries=17`, `failures=0`, `fallback_cases=0` trên 351 `requests`). Khi tăng lên điều kiện `fault=0.2`, tỷ lệ lỗi vượt quá ngưỡng che phủ của 3 lần thử: có 101 `retries` nhưng vẫn còn 3 `failures` (`transient`) dẫn tới 3 `fallback_cases` (tỷ lệ fallback 3% số case).
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Vì mỗi lần `ResilientGateway.call()` gặp lỗi tạm thời (503) sẽ thử gọi lại server (tối đa 2 lần retry thêm), làm tăng số lời gọi thực tế tới server (`server_calls = requests + retries`, do `cache_hits = 0`). Cụ thể: ở `fault=0`, `server_calls - requests = 351 - 351 = 0`; ở `fault=0.05`, `server_calls` (368) lớn hơn `requests` (351) đúng `17` lần (`+4.84%`); ở `fault=0.2`, `server_calls` (446) lớn hơn `requests` (345) đúng `101` lần (`+29.28%`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở điều kiện `fault=0.2`, có 3 case bị fallback: `L3A_MOCK_039` (lỗi `get_order_items` sau 3 lần thử), `L3A_MOCK_083` (lỗi `get_refunds` sau 3 lần thử), và `L3A_MOCK_089` (lỗi `get_order` sau 3 lần thử). Khi gặp `GatewayError(transient)`, CLI chặn suy đoán bằng `fallback.py`: cả 3 case bị hạ cấp về `primary_issue="insufficient_evidence"`, `case_status="needs_investigation"`, `confidence=0.2`, `recommended_refund_brl=0`, và `resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"]`, thay vì đưa ra kết luận nghiệp vụ đầy đủ như ở điều kiện `fault=0`.

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Kịch bản `server_503_twice`**: Trong điều kiện server trả lỗi 503 hai lần liên tiếp, client `naive` crash ngay ở `calls=1` với `RuntimeError: 503 service unavailable`. Trong `resilience.py`, hàm `classify()` nhận diện marker `"503"` / `"unavailable"` là `ErrorKind.TRANSIENT`, sau đó `ResilientGateway.call()` thực hiện vòng lặp retry có giới hạn (`RetryPolicy(max_attempts=3)`) kèm `delay()` (exponential backoff + jitter), giúp request tự thử lại 2 lần (`retry=2`, tổng `calls=4`) và kết thúc ở trạng thái `OK`.
- **Kịch bản `duplicate_calls`**: Client `naive` gửi cả `5` lời gọi trùng lặp lên server (`calls=5`), gây lãng phí và có thể sinh nhiều `evidence_ref` dư thừa. `ResilientGateway` trong `resilience.py` tạo `idempotency_key(case_id, tool_name, arguments)` kết hợp `_cache` và `_inflight` để deduplicate `3` lần gọi trùng (`dedup=3`), chỉ gửi đúng `2` lần gọi thực tế tới server (`calls=2`) mà vẫn trả về kết quả nhất quán.

## 3. Phân tích 3 case

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

- **Case ID**: `L3A_MOCK_007`
- **Lời khách nói**: *"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"*
- **Agent và tool đã gọi**: `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")` và nhận được `data.found = false`.
- **`evidence_ref` đã dùng**: `ev_MOCK_-v4WVT6zN9Dq_Q4i_CihI1y6F_0hlFeF`.
- **Kết luận và lý do**: `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.25`, `recommended_refund_brl = 0.0`, `responsible_parties = [{"party_type": "unknown", "party_id": null}]`. Dù khách khẳng định đã thanh toán, dữ liệu từ MCP xác nhận đơn hàng không tồn tại (`found=false`). Hệ thống coi đây là **bằng chứng của sự vắng mặt**, dừng điều tra ngay thay vì suy đoán hay gọi thêm các tool khác, đảm bảo không bịa đặt kết luận.

### 3.2 Một case có `data_conflicts`

- **Case ID**: `L3A_MOCK_021`
- **Lời khách nói**: *"Order be8e82214fcaada34c6b645f54e20737 arrived 22 days late. I want compensation."*
- **Agent và tool đã gọi**:
  - `order-agent` gọi `get_order` (`ev_MOCK_a0wB4jI_eLjvbmA7t86fkSuDM4UaT-Wj`) và `get_order_items` (`ev_MOCK_hlH5i1X-SakfBmSxwu_gqJVk09R-Z1R6`).
  - `shipment-agent` gọi `get_shipment` (`ev_MOCK_pR--lB_CAKiQB_RK-2JQrOvTLtBC5nt9`).
  - `policy-agent` gọi `get_policy(topic="data_sources")` (`ev_MOCK_mxklmSwL5y-sm48erizczi52pyxx0Ato`) và `get_policy(topic="late_delivery")` (`ev_MOCK_K13EkfTjHzhgKLpJa66vLFlRthgCLtgv`).
- **Xung đột & kết luận**: Trường `order.order_delivered_customer_date` khác với `shipment.delivered_at`. Theo `get_policy(topic="data_sources")`, dữ liệu tracking của hãng vận chuyển (`shipment`) là nguồn chuẩn nên được chọn (`resolution_code = "CARRIER_TRACKING_AUTHORITATIVE"`). Dựa trên ngày giao từ `shipment`, đơn giao trễ so với `estimated_delivery_date` (tính theo ngày lịch), nhưng seller bàn giao đúng hạn trước `shipping_limit_date` → kết luận `primary_issue = "late_delivery_logistics"`, `case_status = "action_required"`, `responsible_parties = [{"party_type": "logistics_provider", "party_id": "carrier_loggi"}]`, hoàn phí ship `recommended_refund_brl = 14.1` BRL, `confidence = 0.92`.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case ID**: `L3A_MOCK_039`
- **Lời khách nói**: *"My package for order c7740e0a4fdfedf93d82593caadc5640 came way after the promised date. Not acceptable."*
- **Vấn đề gặp phải**: Ở điều kiện `fault=0.2`, case này bị rơi vào **fallback sai** (`insufficient_evidence`, `confidence=0.2`, `recommended_refund_brl=0.0`) do `get_order_items` gặp lỗi `503 service unavailable` ở cả 3 lần thử (`RetryPolicy(max_attempts=3)`), khiến hệ thống bỏ lỡ kết luận đúng là lỗi giao trễ do seller.
- **Đối chiếu ở điều kiện sạch (`fault=0` / `final`)**: `order-agent` gọi `get_order` (`ev_MOCK__TQX-CzF_Hk4fg9QEobJ9lWtje9iEw8L`) và `get_order_items` (`ev_MOCK_AdL9wA9RIN6mSmvYe-oGPLXjasmbZhEd`), `shipment-agent` gọi `get_shipment` (`ev_MOCK_51_um26Ab0NNaQdRJtrVpkTKuU6RTfZl`), `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_of-naQ_c76nqQk-fx6VbB8EN-DQg_L-L`). Kết luận đúng là `primary_issue = "late_delivery_seller"`, `case_status = "action_required"`, hoàn `19.32` BRL (`confidence = 0.95`), bên chịu trách nhiệm là seller `3db66a856d18a9cba7c9241fc5221c50`.
- **Cách cải thiện**: Có thể dùng `gateway.try_call("get_order_items", ...)` để giữ lại phần evidence `get_order` đã lấy được hoặc cân nhắc tăng `max_attempts` khi chạy ở môi trường mạng tỷ lệ lỗi cao (tuy nhiên vẫn giữ ngưỡng giới hạn retry để tránh treo luồng).

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Các tình huống `refund`, `duplicate_charge`, `payment_mismatch` và xung đột nguồn là dữ liệu tổng hợp bổ sung, nên phân bố lỗi và quy tắc xử lý có tính chất chuẩn hóa hơn nhiều so với dữ liệu vận hành thực tế vốn nhiều ngoại lệ. |
| Lời khiếu nại sinh từ mẫu câu | Bộ phân loại ý định rule-based (`_classify_intent`) đạt độ chính xác cao trên các mẫu câu tiếng Anh cố định; nếu gặp tin nhắn khách hàng thật viết tự do, đa ngôn ngữ hoặc diễn đạt mơ hồ, rule-based sẽ dễ phân loại sai nhánh nếu không có LLM hỗ trợ. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 được tiêm độc lập trên từng request tại local nên phản ánh tốt hành vi retry/backoff, nhưng chưa mô phỏng được các sự cố thực tế như nghẽn mạng kéo dài, lỗi đồng bộ database giữa các microservice hoặc lỗi phân mảnh dữ liệu theo vùng. |
| Chấm bằng scorer so với đáp án có sẵn | Điểm số phản ánh mức độ khớp với bộ đáp án và cấu trúc schema quy định (ví dụ `confidence`, `cause_code`, `evidence_refs`), chưa đo được trải nghiệm giao tiếp thực tế với khách hàng hay chi phí vận hành của bộ phận CSKH. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Tài liệu đã đọc**: [README.md](../../README.md), [docs/GUIDE.md](../../docs/GUIDE.md), [docs/mock-server.md](../../docs/mock-server.md), [docs/resilience.md](../../docs/resilience.md), [RUBRIC.md](../../RUBRIC.md), [contracts/schemas/l3a-output-v2.schema.json](../../contracts/schemas/l3a-output-v2.schema.json), và [contracts/scoring/scoring-policy-v2.json](../../contracts/scoring/scoring-policy-v2.json).
- **Công cụ AI hỗ trợ**: Sử dụng trợ lý AI (Antigravity) để hỗ trợ thiết kế cấu trúc multi-agent trong `src/student_agent/workflow.py`, kiểm tra lint/audit 100 outputs & trace, và tổng hợp số liệu từ `results/runs.csv` vào báo cáo. Toàn bộ logic nghiệp vụ, kịch bản thí nghiệm và kết quả đều được tự chạy kiểm chứng thực tế trên máy cá nhân.

## 6. Bonus (nếu làm)

Đã hoàn thành cả hai bài nâng cao trong thư mục `advanced/` (chi tiết cách chạy tại [advanced/README.md](../../advanced/README.md)):

### 6.1 MCP Apps (`advanced/mcp_apps/`)

- **Triển khai**: MCP server `case-review` ([server.py](../../advanced/mcp_apps/server.py)) dùng `mcp.server.apps.Apps`:
  - `review_case(case_id)` gắn với `ui://case-review/review.html` (`text/html;profile=mcp-app`), chỉ đọc `outputs/` và `traces/trace.jsonl`, kiểm tra và gắn nhãn `"không liên kết"` cho các `evidence_ref` không có `tool_result_consumed`.
  - `flag_case(case_id, reason_code)` có `visibility=["app"]`, ghi idempotent vào `review/flags.jsonl` (không sửa `outputs/`).
  - `list_cases()` và `list_flagged()` cho model/host.
  - Validate `case_id` bằng `CASE_ID_PATTERN` (chặn `../secrets`) và `reason_code` theo regex `^[A-Z][A-Z0-9_]{2,79}$`; HTML tự chứa, chỉ nhận `event.source === window.parent`, render bằng `textContent`.
- **Kiểm thử in-process (`advanced/mcp_apps/test_mcp_apps.py`)**: `test_mcp_apps_case_review_end_to_end` PASS bằng `mcp.Client(server)`.
- **Ảnh chụp UI**:

![MCP Apps Case Review UI](images/mcp-apps-review.png)

- **Thảo luận**:
  1. *Tách server duyệt khỏi Evidence Gateway*: Để đảm bảo nguyên tắc least-privilege và tính toàn vẹn audit — giao diện duyệt của người vận hành chỉ được đọc kết quả đã xuất (`outputs/`, `traces/`), không thể gọi tool lấy dữ liệu thô mới hay làm nhiễu `audit.jsonl`.
  2. *Khi nào cần người duyệt trước khi hoàn tiền*: Khi `confidence` thấp (ví dụ `< 0.7`), số tiền hoàn lớn, có `data_conflicts` chưa tự động giải quyết được, hoặc có `evidence_ref` `"không liên kết"`.
  3. *Dữ liệu không được qua `postMessage`*: `MCP_API_KEY`, `.env`, prompt, chain-of-thought, và dữ liệu cá nhân nhạy cảm không cần thiết.

### 6.2 AG-UI (`advanced/ag_ui/`)

- **Triển khai**: Web app Starlette + SSE ([server.py](../../advanced/ag_ui/server.py)) bọc `solve_case` bằng `ObservingGateway` và `ObservingTrace` (ghi trace riêng ra `traces/agui-trace.jsonl`, không trộn vào `traces/trace.jsonl`):
  - Stream đầy đủ `RUN_STARTED`, `STATE_SNAPSHOT`, `STEP_STARTED`/`STEP_FINISHED`, `TOOL_CALL_START/ARGS/END/RESULT` (chỉ mang tóm tắt `{evidence_ref, domain, found}`), `STATE_DELTA` (JSON Patch), `TEXT_MESSAGE_*`, kết thúc bằng `RUN_FINISHED` hoặc `RUN_ERROR`.
  - Hỗ trợ chat hỏi đáp tiếp trong cùng `threadId` chỉ dựa trên `output` đã điều tra.
- **Kiểm thử (`advanced/ag_ui/test_ag_ui.py`)**: `test_agui_ordering_state_patch_and_followup` và `test_agui_solver_error_emits_run_error` đều PASS.
- **Ảnh chụp Timeline & Chat**:

![AG-UI Timeline and Chat](images/ag-ui-timeline-chat.png)

- **Thảo luận**:
  1. *Vì sao `TOOL_CALL_RESULT` chỉ mang tóm tắt*: Giảm băng thông stream SSE và tránh rò rỉ dữ liệu thô/PII của đơn hàng ra frontend.
  2. *Khi nào gửi lại `STATE_SNAPSHOT`*: Khi bắt đầu một run mới, khi client kết nối lại (reconnect) sau mất mạng, hoặc khi số lượng `STATE_DELTA` tích lũy quá lớn.
  3. *Khi người dùng đóng tab giữa chừng*: Backend phát hiện `request.is_disconnected()` nên hủy `asyncio.Task` điều tra đang chạy để giải phóng tài nguyên và tránh gọi thêm MCP không cần thiết.
