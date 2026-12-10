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

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
