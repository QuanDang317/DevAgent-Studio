---
name: sales-auto-report
description: Thu thập, làm sạch dữ liệu bán hàng đa nguồn (JSON/Excel/CSV), truy vấn SQLite quan hệ (JOIN/CTE/Window Functions) và xuất báo cáo định kỳ ngày/tuần/tháng (.md/.docx/.png) bằng Ollama Offline (qwen2.5:3b) với tùy chọn Hybrid fallback.
---

# Sales Auto-Report Skill (Team-Agents + OpenClaw Integration)

Skill này hướng dẫn OpenClaw thực hiện trọn vẹn quy trình **Multi-Source ETL → Read-Only SQL Analytics → Periodic Auto-Report** hoàn toàn trên hạ tầng nội bộ, dùng chung kho dữ liệu với **Team-Agents**.

## Đường dẫn làm việc
- Thư mục dự án: `<PROJECT_ROOT>`
- Python venv: `<PROJECT_ROOT>\.venv\Scripts\python.exe`
- Dữ liệu thô đa nguồn: `workspace\raw_data\` (`customers_raw.json`, `products_raw.xlsx`, `orders_raw.csv`)
- Kho dữ liệu quan hệ SQLite: `workspace\analytics\sales_warehouse.db` (`customers`, `products`, `orders`, `order_items`, `etl_runs`, `etl_rejects`)
- Thư mục báo cáo đầu ra: `workspace\reports\<daily|weekly|monthly>\`

## Quy trình thực thi (Workflow)

1. **Bước 1 — Chạy ETL làm sạch dữ liệu đa nguồn & nạp Idempotent:**
   ```cmd
   cd /d <PROJECT_ROOT> && .venv\Scripts\python.exe -m backend.analytics_cli etl --auto-seed
   ```
   - Kiểm tra JSON trả về: số dòng đã nạp (`loaded`) và số dòng bẩn/trùng/vi phạm khóa ngoại bị cách ly (`rejected_rows`, `reject_samples`).

2. **Bước 2 — Truy vấn KPI (JOIN + CTE + Window Functions) hoặc SQL chỉ đọc tùy chọn:**
   ```cmd
   cd /d <PROJECT_ROOT> && .venv\Scripts\python.exe -m backend.analytics_cli kpi --period monthly
   ```
   - Hoặc truy vấn SQL tùy chỉnh an toàn (bắt buộc `SELECT`/`WITH`, chạy SQLite `mode=ro`):
   ```cmd
   cd /d <PROJECT_ROOT> && .venv\Scripts\python.exe -m backend.analytics_cli sql --query "SELECT region, COUNT(*) AS customer_count FROM customers GROUP BY region"
   ```

3. **Bước 3 — Xuất báo cáo định kỳ Ngày / Tuần / Tháng (`.md`, `.docx`, biểu đồ `.png` + AI Insight):**
   ```cmd
   cd /d <PROJECT_ROOT> && .venv\Scripts\python.exe -m backend.analytics_cli report --period <daily|weekly|monthly> --mode offline --formats md,docx
   ```
   - Mặc định luôn dùng `--mode offline` (Ollama local `qwen2.5:3b`) để bảo mật dữ liệu nội bộ.
   - Chỉ chuyển sang `--mode hybrid` (Ollama Offline → fallback Groq/Cloud nếu Ollama lỗi) khi người dùng yêu cầu rõ ràng.

4. **Bước 4 — Kiểm chứng & Tóm tắt bàn giao:**
   - Đọc đường dẫn file trong `artifacts` trả về từ lệnh `report`.
   - Trả về bản tóm tắt ngắn gọn cho người dùng gồm: Doanh thu thuần, Lợi nhuận gộp, Tỷ lệ hủy, Số dòng bị cách ly ở `etl_rejects`, và đường dẫn chính xác tới các file `.md` / `.docx` / `.png`.

## Nguyên tắc an toàn (Bắt buộc)
- **Chỉ đọc trên SQL:** Không bao giờ chạy `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER` trên `sales_warehouse.db` (CLI đã khóa kép bằng regex allowlist + SQLite `mode=ro`).
- **Không tự bịa số liệu:** Mọi con số KPI phải trích xuất nguyên văn từ đầu ra JSON của `analytics_cli`.
- **Offline-first:** Không gửi dữ liệu kinh doanh lên Cloud khi đang chạy ở chế độ `--mode offline`.
