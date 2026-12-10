# Báo cáo Day 24 · Track 3 · Nguyễn Trọng Khiêm · 2A202604109

Fork: https://github.com/KhiemNTK/K5-L3B-Track3-Day24-NguyenTrongKhiem-2A202604109-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: <điền mã commit sau khi commit>

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503 (`fault-rate=0`), mọi trong ~351 request đều thành công ngay lần gọi đầu tiên nên không kích hoạt retry và không có fallback. |
| `fault=0.05` | ~18 (15–22) | 0 | Với 351 request và xác suất lỗi `p=0.05`, kỳ vọng số lần retry ở vòng đầu là `351 * 0.05 ≈ 17.55` (cộng thêm ~0.9 lần ở vòng 2). Xác suất 1 request lỗi cả 3 lần liên tiếp (`RetryPolicy.max_attempts=3`) là `0.05^3 = 0.000125` (~0.044 case trên toàn bộ 351 request), nên retry che hết lỗi và `fallback_cases` dự kiến bằng 0. |
| `fault=0.2` | ~84 (75–95) | ~3 (2–4) | Với `p=0.2`, kỳ vọng số retry cho 351 request là `351 * (0.2 + 0.2^2) ≈ 84.2`. Xác suất một request fail cả 3 lần liên tiếp là `0.2^3 = 0.008`, tương ứng khoảng `351 * 0.008 ≈ 2.8` request bị văng `GatewayError(transient)` dẫn tới khoảng 2–4 `fallback_cases` (một case có thể dừng sớm ngay ở tool đầu tiên nếu tool đó fail hết retry). |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

<điền đối chiếu>

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.05` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |
| `fault=0.2` | <điền> | <điền> | <điền> | <điền> | <điền> | <điền> |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- Retry che được lỗi tới mức `fault` nào? <điền>
- Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu? <điền>
- Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case? <điền>

## 2. Naive so với resilient (`day24 simulate`)

<điền bảng kết quả `day24 simulate`>

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó: <điền>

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
