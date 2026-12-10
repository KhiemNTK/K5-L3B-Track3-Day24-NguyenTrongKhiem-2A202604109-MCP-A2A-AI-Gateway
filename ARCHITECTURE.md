# Architecture Record · Day 24 · Track 3

## 1. System overview

Hệ thống điều tra khiếu nại thương mại điện tử được tổ chức theo mô hình **Coordinator + Specialist Agents + Verifier**, giao tiếp với dữ liệu hoàn toàn qua **MCP Evidence Gateway** thông qua `ResilientGateway` (`src/student_agent/resilience.py`) và ghi nhận toàn bộ luồng phối hợp vào `TraceWriter` (`src/student_agent/trace.py`).

```text
inputs/<case_id>.json
   │
   ▼
Coordinator (workflow.solve_case)
   ├── task_assigned ──▶ Order Agent ──▶ get_order, get_order_items ──▶ ResilientGateway ──▶ MCP Server
   ├── task_assigned ──▶ Refund Agent ─▶ get_refunds ──────────────────▶ ResilientGateway ──▶ MCP Server
   ├── task_assigned ──▶ Payment Agent ▶ get_payments ─────────────────▶ ResilientGateway ──▶ MCP Server
   ├── task_assigned ──▶ Shipment Agent ▶ get_shipment ────────────────▶ ResilientGateway ──▶ MCP Server
   ├── task_assigned ──▶ Policy Agent ─▶ get_policy(topic) ────────────▶ ResilientGateway ──▶ MCP Server
   │
   ▼ (handoff + consumed evidence_refs)
Verifier (_verify_output) ──▶ kiểm tra invariants ──▶ verification_completed
   │
   ▼
outputs/<case_id>.json + traces/trace.jsonl
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Tool được phép gọi | Output/handoff |
| --- | --- | --- | --- | --- |
| Coordinator | `case` (`case_id`, `referenced_order_ids`, `customer_message`) | Phân loại intent ban đầu (`_classify_intent`), điều phối tuần tự các specialist agent, tổng hợp dự thảo output | Không gọi MCP tool | `task_assigned` tới từng agent; tổng hợp draft output gửi Verifier |
| Order/item (`order-agent`) | `case_id`, `order_id` | Kiểm tra sự tồn tại và trạng thái đơn hàng; chỉ gọi `get_order_items` khi cần tính tổng giá trị đơn, `shipping_limit_date` hoặc `seller_id` | `get_order`, `get_order_items` | `handoff`: `ORDER_NOT_FOUND`, `ORDER_FOUND_<STATUS>`, `ITEMS_FOUND` / `ITEMS_EMPTY` |
| Refund (`refund-agent`) | `case_id`, `order_id` | Kiểm tra trạng thái các lệnh hoàn tiền hiện có (`pending`, `failed`) khi khách hỏi về hoàn tiền | `get_refunds` | `handoff`: `REFUNDS_FOUND` / `NO_REFUNDS_RECORDED` |
| Payment (`payment-agent`) | `case_id`, `order_id` | Kiểm tra các giao dịch `captured`, phát hiện trùng `authorization_id` + số tiền (`duplicate_charge`), thu thừa (`payment_mismatch`) hoặc chia nhỏ hợp lệ (`valid_split_payment`) | `get_payments` | `handoff`: `CAPTURED_PAYMENTS_FOUND`, `NO_CAPTURED_PAYMENT`, `PAYMENTS_ANALYZED`, `PAYMENTS_NOT_FOUND` |
| Shipment (`shipment-agent`) | `case_id`, `order_id` | Kiểm tra thời gian bàn giao cho hãng vận chuyển, ngày giao thực tế, ngày dự kiến và phát hiện xung đột ngày giao với bản ghi đơn hàng | `get_shipment` | `handoff`: `SHIPMENT_FOUND` / `SHIPMENT_NOT_FOUND` |
| Policy (`policy-agent`) | `case_id`, `topic` | Truy vấn luật nghiệp vụ chính thức (`refund`, `refund_sla`, `payments`, `late_delivery`, `data_sources`) để xác định công thức hoàn tiền và bên chịu trách nhiệm | `get_policy` | `policy_decided` + `handoff` |
| Verifier (`verifier`) | Draft output + danh sách `consumed_refs` | Kiểm tra toàn vẹn chéo giữa các trường, tiền hoàn, provenance của `evidence_refs` và confidence; hạ cấp nếu vi phạm | Không gọi MCP tool | `verification_completed` (`PASS` hoặc `DOWNGRADED_*`) |

## 3. Giao tiếp giữa các agent

- **Message envelope & correlation**: Mọi bước điều phối đều gắn chặt với `case_id` của phiên điều tra hiện tại. Coordinator giao việc qua `TraceHelper.assign(target, decision_code)` và nhận lại kết quả nghiệp vụ kèm `handoff(actor, decision_code)`.
- **Điều kiện handoff**:
  - Nếu `order-agent` nhận `found=false`, luồng dừng ngay và trả về `insufficient_evidence` (không gọi tiếp specialist để tránh nhiễu domain).
  - Nếu `order_status` là `canceled` hoặc `unavailable`, Coordinator chuyển thẳng sang `payment-agent` (và `get_order_items` đối với `unavailable`).
  - Các nhánh `refund_check`, `delivery`, `payment` được kích hoạt có điều kiện theo intent và dữ liệu thực tế từ `order-agent`.
- **Timeout & chống vòng lặp**: Luồng điều phối là đồ thị có hướng không chu trình (DAG) chạy tuần tự từng nhánh rõ ràng nên không thể xảy ra vòng lặp vô hạn giữa các agent. Mỗi lời gọi MCP chịu giới hạn `call_timeout = 60.0s` ở `ResilientGateway`. Trace chỉ ghi các `event_type`, `actor`, `target`, `decision_code`, `tool_name`, `evidence_refs`; tuyệt đối không ghi prompt hay dữ liệu cá nhân.

## 4. Evidence lifecycle

1. **Xác thực MCP response**: Mọi phản hồi từ MCP Server đều được `ResilientGateway` kiểm tra hợp lệ theo contract `mcp-evidence-response-v1.schema.json`.
2. **Ghi nhận tiêu thụ (`tool_result_consumed`)**: Ngay khi specialist agent đọc dữ liệu từ một evidence, `TraceHelper.consume()` lưu `evidence_ref` vào danh sách `consumed_refs` (khử trùng lặp theo thứ tự) và emit sự kiện `tool_result_consumed` với `actor`, `tool_name`, `evidence_refs`.
3. **Liên kết vào output & cách ly theo case**: Mọi `evidence_ref` trong `output["evidence_refs"]` đều bắt nguồn từ `consumed_refs` của chính `case_id` đó. `idempotency_key(case_id, tool_name, arguments)` bao gồm `case_id`, đảm bảo evidence không bao giờ bị tái sử dụng chéo giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, CLI ghi case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (`data.found=false` hoặc 404) | Không: cache âm theo idempotency key | Coi là bằng chứng vắng mặt (`insufficient_evidence`, `confidence=0.25`, `refund=0`) | `handoff` (`*_NOT_FOUND`), `verification_completed` (`PASS`) |
| Response sai evidence contract | Không | `GatewayError(invalid_response)`, CLI fallback về `insufficient_evidence` | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc (`_classify_intent` thuần rule-based đang được dùng mặc định) | Không trace prompt |
| Source conflict | Không | Hỏi `get_policy(topic="data_sources")`, chọn nguồn `shipment` làm nguồn chuẩn cho `delivered_at`, ghi nhận vào `data_conflicts` | `task_assigned`, `tool_result_consumed`, `policy_decided` (`RESOLVE_DELIVERY_DATE_CONFLICT`) |
| Invalid specialist result | Không | Verifier (`_verify_output`) phát hiện vi phạm invariant và hạ cấp toàn bộ kết luận về `insufficient_evidence` / `needs_investigation` (`confidence=0.25`, `refund=0`) | `verification_completed` (`DOWNGRADED_*`) |

## 6. Verification invariants

Trước khi trả kết quả cuối cùng, `_verify_output()` kiểm tra 6 bất biến bắt buộc:
1. **Schema & kiểu dữ liệu**: Output tuân thủ `day24-l3a-output-v2` (được kiểm tra lại bởi `day24 validate`).
2. **Tổng tiền hoàn (`money totals`)**: `round(sum(refund_lines[].amount_brl), 2)` phải bằng `round(recommended_refund_brl, 2)` (sai số <= 0.01).
3. **Nhất quán trạng thái và hành động**: `case_status == "no_action"` bắt buộc `recommended_refund_brl == 0` và `refund_lines` rỗng; `case_status == "action_required"` bắt buộc có ít nhất 1 `resolution_actions`.
4. **Provenance & claim linkage**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải nằm trong tập `consumed_refs` đã ghi `tool_result_consumed` trong trace của đúng `case_id` đó.
5. **Giới hạn confidence**: `0.0 <= confidence <= 1.0`.
6. **Bất biến `insufficient_evidence`**: Nếu `primary_issue == "insufficient_evidence"` thì `recommended_refund_brl == 0` và `confidence <= 0.4`.

## 7. Reproducibility

- **Môi trường & phụ thuộc**: Python 3.12.10, cài đặt theo `pyproject.toml` (`mcp<3,>=2`, `httpx2<3,>=2`, `jsonschema<5,>=4.25`, `pytest<9,>=8.4`, `ruff<1,>=0.12`).
- **Cấu hình chạy**: Chỉ sử dụng rule-based classifier (`LLM_PROVIDER=` rỗng trong `.env`), không phụ thuộc non-determinism của LLM.
- **Retry & concurrency**: `RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0, jitter=0.25, call_timeout=60.0)` trong `resilience.py`.
- **Lệnh tái lập**:
  - Khởi động server: `day24 mock-server` (hoặc `--fault-rate <0|0.05|0.2>` cho thí nghiệm độ bền).
  - Chạy đánh giá: `day24 run --note "<note>"` và `day24 validate`.
  - Kiểm thử offline & đóng gói: `pytest -q`, `day24 simulate`, `day24 package`, `day24 verify --mssv 2A202604109`.
