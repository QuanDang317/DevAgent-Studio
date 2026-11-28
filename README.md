<div align="center">

# 🚀 DevAgent Studio (Team AI Studio)

**Local-First & Offline-Ready Multi-Agent AI Engineering Workspace**  
*Phối hợp 5 AI Agent cho Lập trình, 100% AI Offline (Ollama), Hybrid RAG (PDF/Word/Excel), Multi-Source ETL & SQL KPI Warehouse, OpenClaw CLI Integration, DuckDB Analytics, Air-Gapped LAN Deployment & Bảo mật thực thi 3 cấp.*

![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-19%20%2B%20TypeScript-61DAFB?style=flat-square&logo=react&logoColor=black)
![Ollama](https://img.shields.io/badge/Ollama-100%25%20Offline%20LLM-111827?style=flat-square)
![SQLite](https://img.shields.io/badge/SQLite-WAL%20%2B%20FTS5-003B57?style=flat-square&logo=sqlite&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-In--Memory%20SQL-FFF000?style=flat-square&logo=duckdb&logoColor=black)
![Docker](https://img.shields.io/badge/Docker-Air--Gapped%20LAN-2496ED?style=flat-square&logo=docker&logoColor=white)
![Tests](https://img.shields.io/badge/Automated%20Tests-105%20Tests%20(10%20Suites)-22C55E?style=flat-square)
![License](https://img.shields.io/badge/License-All%20Rights%20Reserved-EF4444?style=flat-square)

[📘 Kiến trúc chi tiết (`ARCHITECTURE.md`)](./ARCHITECTURE.md) · [🤖 OpenClaw Offline Integration (`openclaw/README.md`)](./openclaw/README.md) · [🌐 Triển khai LAN Air-Gapped (`docs/LAN_DEPLOYMENT_GUIDE.md`)](./docs/LAN_DEPLOYMENT_GUIDE.md) · [✨ Tính năng (`FEATURES.md`)](./FEATURES.md)

</div>

---

## ✨ Năng lực chính (Phase 0 – 5C)

| Nhóm năng lực | Chi tiết tính năng đã triển khai |
| :--- | :--- |
| **🛡️ Phase 0 — Tin cậy, Bảo mật & Điều phối** | • **Tool Permission Engine 3 cấp (`LOW` / `MEDIUM` / `HIGH`)** thực thi cứng ở backend theo vai trò Agent & `owned_paths`, lưu đầy đủ **Audit Log** đã ẩn bí mật.<br>• **Security Hardening**: Phê duyệt một lần ràng buộc **SHA-256 digest** (chống TOCTOU), phân quyền giao tiếp đồng đội theo nguyên tắc **least-privilege intersection** (`ask_teammate` không kế thừa approval), khóa đồng thời theo kênh (`asyncio.Lock`), và bảo vệ ghi đè editor (`create_only` + `expected_mtime`).<br>• **Task-Based Orchestration (`Task Graph + Task Contract`)**, **Adaptive Routing** và **SQLite Persistent Job Queue (`bg_worker`)**. |
| **💻 Phase 1 — AI Coding Workspace & Git Safety** | • **Sửa code an toàn (`edit_file`)** kiểm tra `expected_sha256`, khớp duy nhất 1 vị trí, ghi atomic & trả diff; tìm kiếm toàn repo (`grep_search`), đọc theo dòng (`read_file_lines`), soi DB SQLite chỉ đọc (`inspect_sqlite`), test API local (`http_request`).<br>• **Git Worktree + Diff Review + Merge/Discard** (kiểm tra khóa `base_sha` & `diff_digest` khi merge) và **Git Snapshot & Rollback** fail-closed.<br>• **Automated Test Runner** (`unittest`/`pytest`/`tsc`/`npm test`) gắn Windows Job Object, **Project Memory** phát hiện `stale`, **Live Web Preview** cô lập (`sandbox="allow-scripts"` + CSP `connect-src 'none'`). |
| **📚 Phase 2 — Đọc PDF/Word/Excel & Local Hybrid RAG** | • Đọc trực tiếp `.pdf` (kèm phát hiện PDF scan), `.docx`, `.xlsx`, code/Markdown và xuất báo cáo Word `.docx` (`export_docx_report`).<br>• **Local Hybrid RAG trên SQLite**: kết hợp **SQLite FTS5 (BM25)** + **Vector Embedding 768 chiều** (ưu tiên Ollama `nomic-embed-text` khi ở Offline Mode, hoặc `gemini-embedding-001` MRL → fallback Ollama → fallback FTS5), gộp điểm **RRF**, **Evidence Gate** chống ảo giác, bọc `<retrieved_context trust="untrusted">`. |
| **📊 Phase 3 — Dataset Engine & Multimodal Vision** | • **Dataset Inspector & DuckDB SQL**: `profile_dataset` (CSV/Excel/Parquet/JSONL gọn nhẹ không tràn token), `query_dataset_sql` (`read_xlsx`/openpyxl fallback, khóa cứng `SET enable_external_access = false;`), `run_data_script` (Matplotlib `Agg`, tự gom biểu đồ `.png`/`.svg` hiện thẳng trong khung chat).<br>• **Multimodal Vision**: tải ảnh chụp màn hình lỗi UI / sơ đồ kiến trúc ngay trên khung chat để Agent nhìn trực tiếp và sửa code. |
| **🎬 Phase 4 — Optional Media Pack & Workflow Templates** | • Chỉnh sửa/nén/ghép ảnh cục bộ bằng **Pillow**, tạo ảnh AI (**Gemini Nano Banana 2.1**), tạo giọng đọc WAV (**Gemini 3.8 Flash TTS**), và **FFmpeg có cấu trúc**.<br>• **Workflow Templates**: **6 mẫu quy trình thực chiến** sẵn có (gồm *ETL Đa nguồn → SQL KPI → Auto-Report định kỳ*) + CRUD tạo mẫu riêng, khởi chạy 1 click. |
| **🔒 Phase 5A — True 100% AI Offline Mode** | • **Chế độ Offline cứng (`offline_mode`)**: chạy hoàn toàn cục bộ trên **Ollama** (`qwen2.5:3b` cho LLM + `nomic-embed-text` cho Embedding) với timeout tách biệt (`180s` LLM / `60s` embedding).<br>• **Chặn tuyệt đối mọi kết nối ra Internet**: khóa toàn bộ external egress ở LLM/fallback, RAG cloud embedding, `http_request` ra ngoài loopback, Gemini Media/TTS và tự động vô hiệu hóa Google Fonts trên giao diện. |
| **📈 Phase 5B — Multi-Source ETL, SQL KPI & Auto-Report Scheduler** | • **Multi-Source ETL (`backend/data_pipeline.py`)**: nạp dữ liệu đa nguồn **JSON + Excel (`.xlsx`) + CSV**, làm sạch & chuẩn hóa, cách ly dòng lỗi vào `etl_rejects`, nạp idempotent vào SQLite Warehouse (`customers`, `products`, `orders`, `order_items`, `etl_runs`, `etl_rejects`).<br>• **SQL KPI Engine**: truy vấn tổng hợp bằng **JOIN + CTE + Window Functions** (`LAG`, `RANK`, `DENSE_RANK`, Rolling 7-period), tự động xuất báo cáo **Markdown (`.md`)**, **Word (`.docx`)** và biểu đồ **PNG (`.png`)**.<br>• **Auto-Report Scheduler (`backend/report_scheduler.py`)**: bộ lập lịch `asyncio` chạy nền định kỳ (**daily / weekly / monthly**) kèm API kích hoạt ngay. |
| **🤖 Phase 5C — OpenClaw CLI Integration & Air-Gapped LAN** | • **OpenClaw Bridge (`backend/analytics_cli.py`)**: CLI mở SQLite chỉ đọc (`?mode=ro` + `PRAGMA query_only`) đi kèm Skill `openclaw/skills/sales-auto-report/SKILL.md` và **Fact-Verification Guardrail 2 lớp** chống model nhỏ (3B) đọc nhầm dấu tăng/giảm hay sai số liệu so với SQL Ground Truth.<br>• **Air-Gapped LAN Deployment**: `docker-compose.lan.yml` dùng mạng Docker `internal: true` (chặn container đi Internet) + **Nginx Reverse Proxy** (`deploy/nginx/team-ai-lan.conf`) giới hạn dải IP LAN RFC 1918, hỗ trợ WebSocket và chặn `/ws/terminal` mặc định trên LAN. |

---

## 🏗️ Kiến Trúc Tổng Thể Hệ Thống

```mermaid
flowchart TD
    USER["Người dùng (localhost:8899 / LAN Nginx :8080)"] --> UI["React 19 + TypeScript (Chat, Run Center, Workspace, Kanban, Settings)"]
    UI -->|HTTP + X-Session-Token / Cookie| API["FastAPI Backend + WebSockets (/ws/events, /ws/terminal)"]

    API --> SEC["Security Guard (Host/ALLOWED_HOSTS, DNS Rebinding, Session Token, CORS, SSRF)"]
    SEC --> ORCH["Task-Based Orchestrator (Task Graph, Adaptive Routing, Git Safety, Memory)"]
    SEC --> WORKER["SQLite Persistent Job Queue (bg_worker) & Auto-Report Scheduler"]

    ORCH --> GW["LLM Gateway (Ollama 100% Offline, Gemini API, Groq, OpenRouter + Quota)"]
    ORCH --> PERM["Tool Permission Engine 3 Cấp (LOW / MEDIUM / HIGH + Digest Approval + Audit Logs)"]
    WORKER --> PERM

    PERM --> G1["Code, Git & Test (edit_file SHA-256, grep, Worktree/Snapshot, Test Runner)"]
    PERM --> G2["Docs & Hybrid RAG (pypdf/docx/xlsx, SQLite FTS5 + 768d Vector RRF)"]
    PERM --> G3["Data & ETL Engine (DuckDB external_access=off, Multi-Source ETL, SQL KPI, Charts)"]
    PERM --> G4["OpenClaw CLI Bridge (analytics_cli RO + Fact-Verification Guardrail)"]

    G1 --> DB["SQLite WAL + Sales Warehouse + Workspace"]
    G2 --> DB
    G3 --> DB
    G4 --> DB
```

---

## 🚀 Cách chạy nhanh

### 1. Chạy trực tiếp trên Windows (Mặc định)
```powershell
# Tạo file cấu hình từ mẫu (tùy chọn, KHÔNG commit .env)
copy .env.example .env

# Khởi chạy ứng dụng tại http://localhost:8899
.\start.ps1
# Hoặc nháy đúp start.bat (dừng bằng stop.bat, rebuild UI bằng rebuild-ui.bat)
```
- **Chế độ 100% AI Offline:** Cài [Ollama](https://ollama.com/), tải `ollama pull qwen2.5:3b` và `ollama pull nomic-embed-text`, sau đó bật **Offline Mode** (`offline_mode`) trong **Cài đặt ⚙️** (hoặc gửi `PATCH /api/settings` với `{"offline_mode": true}`).
- **Chế độ Cloud / Hybrid:** Điền `GEMINI_API_KEY` (hoặc Groq/OpenRouter) trong phần Cài đặt ⚙️.

### 2. Chạy bằng Docker (Local hoặc LAN Air-Gapped)
```bash
# Local (bind 127.0.0.1:8899)
docker compose up --build -d

# LAN Air-Gapped (Docker internal: true + Nginx Reverse Proxy)
docker compose -f docker-compose.lan.yml up -d --build
```
> 📖 Xem hướng dẫn cấu hình IP allowlist, Firewall và kiểm chứng cách ly Internet tại **[docs/LAN_DEPLOYMENT_GUIDE.md](./docs/LAN_DEPLOYMENT_GUIDE.md)**.

### 3. Chạy OpenClaw & CLI Phân tích KPI Offline
```powershell
.\.venv\Scripts\python.exe -m backend.analytics_cli etl --auto-seed
.\.venv\Scripts\python.exe -m backend.analytics_cli kpi --period monthly
.\.venv\Scripts\python.exe -m backend.analytics_cli report --period monthly --mode offline --formats md,docx
```
> 📖 Xem hướng dẫn tích hợp OpenClaw chi tiết tại **[openclaw/README.md](./openclaw/README.md)**.

---

## 🧪 Bộ kiểm thử tự động (105 Tests / 10 Suites)

Toàn bộ kiểm thử chạy cô lập trên DB/thư mục tạm, bao phủ Bảo mật, Offline Mode, Permission Engine, Git Worktree/Snapshot, Hybrid RAG, DuckDB Isolation, Multi-Source ETL & SQL KPI, Report Scheduler, OpenClaw CLI Guardrail và LAN Host/Origin Security:

```powershell
# 1. Kiểm tra cú pháp Python toàn bộ backend
python -m compileall -q backend

# 2. Chạy toàn bộ 105 tests Backend (10 suites)
python -B -m unittest discover -s backend/tests -q

# 3. Kiểm tra TypeScript & build Frontend
cd frontend && npm ci && npx tsc -b --noEmit && npm run build
```

---

## 📸 Giao Diện & Demo Thực Tế

### 1. Run Center — Audit Log 3 Cấp (`LOW / MEDIUM / HIGH`), Timeline & Token/Cost
![Run Center Audit Log](./media/run-center-audit-log.jpg)

### 2. Multi-Agent Thực Thi Chuỗi Tool & Tạo File Artifacts Trực Tiếp Trong Chat
![Agent tạo file artifacts](./media/agent-artifacts-chat.jpg)

### 3. Kho Tri Thức Cục Bộ — Local Hybrid RAG (SQLite FTS5 + Embedding 768d)
![Kho tri thức Hybrid RAG](./media/rag-knowledge.jpg)

### 4. Dataset Inspector & Truy Vấn SQL Nhanh Bằng DuckDB (`44 ms`)
![Dataset Inspector DuckDB](./media/dataset-inspector.png)
![Truy vấn SQL DuckDB](./media/duckdb-sql-query.png)

### 5. Phòng Họp Chung Multi-Agent, Mẫu Quy Trình & Worktree Cô Lập
![Phòng họp chung Multi-Agent](./media/chat-workspace.jpg)

### 6. Workspace Editor & Terminal Tích Hợp (Đã Xác Thực Phiên & Ẩn API Keys)
![Workspace và Terminal tích hợp](./media/workspace-terminal.png)

### 7. Bảng Điều Khiển Quota, Hiệu Suất & Tạm Dừng Khẩn Cấp
![Quota và Hiệu suất](./media/quota-dashboard.png)

---

## 🔒 License & Source-Available Notice

**Copyright © 2026 QuanDang317 — All Rights Reserved.**  
Source code in this repository is made publicly viewable **solely for portfolio review and technical evaluation**. Please see [LICENSE](./LICENSE) for terms.
