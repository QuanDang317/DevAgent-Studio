# Tích hợp OpenClaw với Team-Agents (Offline-First + Hybrid Fallback)

Thư mục này lưu trữ Skill, cấu hình mẫu và tài liệu đối chiếu giữa **Team-Agents** (Custom Multi-Agent Orchestrator tự xây) và **OpenClaw** (CLI Agent Gateway chuẩn hóa bằng `SKILL.md`).

## 1. Cấu trúc tích hợp
- `openclaw/skills/sales-auto-report/SKILL.md`: Skill chuẩn OpenClaw nối thẳng tới `python -m backend.analytics_cli` (đã đồng bộ sang `%USERPROFILE%\.openclaw\skills\sales-auto-report\SKILL.md`).
- `openclaw/openclaw.offline-hybrid.example.json`: Cấu hình mẫu **Offline-First** (`ollama/qwen2.5:3b` làm `primary`, tùy chọn Online fallback qua `fallbacks`, kèm lịch `cron` tự chạy báo cáo ngày/tháng).
- `backend/analytics_cli.py`: Cầu nối CLI dùng chung kho dữ liệu `workspace/analytics/sales_warehouse.db` của Team-Agents (hỗ trợ `etl`, `kpi`, `sql` chỉ đọc `mode=ro`, và `report --mode offline|hybrid`).

## 2. Lệnh kiểm chứng nhanh
```powershell
# Kiểm tra model & skill trên OpenClaw
openclaw models status
openclaw skills list

# Chạy trực tiếp quy trình mà Skill sales-auto-report gọi
.\.venv\Scripts\python.exe -m backend.analytics_cli etl --auto-seed
.\.venv\Scripts\python.exe -m backend.analytics_cli kpi --period monthly
.\.venv\Scripts\python.exe -m backend.analytics_cli report --period monthly --mode offline --formats md,docx
```

## 3. So sánh kiến trúc: Tự build Team-Agents vs Triển khai OpenClaw
| Tiêu chí | Team-Agents (Custom Multi-Agent) | OpenClaw (CLI Agent + Skill) |
| :--- | :--- | :--- |
| **Điểm mạnh cốt lõi** | Kiểm soát sâu vòng đời 5 Agent phối hợp, Git Worktree Diff Review, Evidence Gate, Permission Engine 3 cấp + Digest Approval, Web UI trực quan. | Triển khai cực nhanh qua `SKILL.md` chuẩn hóa, có sẵn Gateway daemon, Cron tích hợp, hệ sinh thái skill đa dạng, dễ nối CLI/tool nội bộ. |
| **Cách kết hợp tối ưu** | Đóng vai trò **Data/Analytics Backend + Multi-Agent Studio** (ETL, SQLite Warehouse, Scheduler, Web UI). | Đóng vai trò **Operator/Skill Runner** gọi thẳng `backend.analytics_cli` bằng Ollama Offline (`qwen2.5:3b`) qua skill `sales-auto-report`. |
| **An toàn dữ liệu** | `offline_mode` chặn toàn bộ 4 đường egress (LLM, RAG, HTTP tool, Gemini media). | `primary: ollama/qwen2.5:3b` trên loopback `127.0.0.1:11434`, SQL bị khóa kép `SELECT/WITH` + SQLite `mode=ro`. |
