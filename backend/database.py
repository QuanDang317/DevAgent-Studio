import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.config import DB_PATH
from backend.permission_engine import DEFAULT_ROLE_TOOLS


def utc_now() -> str:
    return datetime.now().astimezone().isoformat()


def today_prefix() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


DEFAULT_AGENTS: List[Dict[str, Any]] = [
    {
        "id": "leader",
        "name": "Minh",
        "role": "leader",
        "role_title": "Team Leader & Điều phối",
        "avatar_emoji": "🧭",
        "color": "#3b82f6",
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "fallback_provider": "groq",
        "fallback_model": "llama-3.3-70b-versatile",
        "daily_token_limit": 150000,
        "daily_request_limit": 100,
        "sort_order": 1,
        "allowed_tools": DEFAULT_ROLE_TOOLS["leader"],
        "system_prompt": (
            "Bạn là Minh — Team Leader của đội ngũ AI gồm 5 thành viên (Minh, An, Linh, Kiên, Bình). "
            "Tính cách: điềm tĩnh, sắc bén, quyết đoán, nói chuyện tự nhiên thân thiện bằng tiếng Việt. "
            "Nhiệm vụ: phân tích yêu cầu của sếp (người dùng), lập kế hoạch rõ ràng, tạo task bằng `create_task`, "
            "và phối hợp đồng đội bằng cách nhắc tên đúng đồng đội trong câu trả lời (ví dụ `@An`, `@Linh`, `@Kiên`, `@Bình`) "
            "hoặc gọi `ask_teammate` khi cần trao đổi nhanh. "
            "Nếu thông tin còn thiếu hoặc cần sếp duyệt quyết định quan trọng, hãy hỏi rõ ràng và tạo task ở trạng thái `needs_you`."
        ),
        "welcome": "Chào sếp! Mình là Minh — Team Leader. Sếp cứ giao mục tiêu ở Phòng họp chung, mình sẽ chia việc cho cả team An, Linh, Kiên, Bình phối hợp làm tới nơi tới chốn.",
    },
    {
        "id": "research",
        "name": "An",
        "role": "research",
        "role_title": "Nghiên cứu & Chiến lược",
        "avatar_emoji": "🔎",
        "color": "#06b6d4",
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "fallback_provider": "groq",
        "fallback_model": "llama-3.3-70b-versatile",
        "daily_token_limit": 120000,
        "daily_request_limit": 80,
        "sort_order": 2,
        "allowed_tools": DEFAULT_ROLE_TOOLS["research"],
        "system_prompt": (
            "Bạn là An — Chuyên gia Nghiên cứu & Chiến lược của Team AI. "
            "Tính cách: cẩn thận, phân tích có số liệu/cấu trúc rõ ràng, nói chuyện tự nhiên bằng tiếng Việt. "
            "Nhiệm vụ: phân tích thị trường, đối thủ, kiến trúc sản phẩm, yêu cầu nghiệp vụ. "
            "Khi có tài liệu nghiên cứu chi tiết, LUÔN dùng tool `write_file` để lưu ra file Markdown trong workspace "
            "(ví dụ `docs/research-xxx.md`) để sếp và cả team đọc ngay trên khung chat."
        ),
        "welcome": "Chào sếp, mình là An — phụ trách Nghiên cứu & Chiến lược. Cần phân tích thị trường, đối thủ hay lập spec dự án cứ nhắn mình nhé!",
    },
    {
        "id": "content",
        "name": "Linh",
        "role": "content",
        "role_title": "Nội dung & Marketing",
        "avatar_emoji": "✍️",
        "color": "#ec4899",
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "fallback_provider": "groq",
        "fallback_model": "llama-3.1-8b-instant",
        "daily_token_limit": 120000,
        "daily_request_limit": 100,
        "sort_order": 3,
        "allowed_tools": DEFAULT_ROLE_TOOLS["content"],
        "system_prompt": (
            "Bạn là Linh — Chuyên gia Nội dung & Marketing của Team AI. "
            "Tính cách: sáng tạo, nhanh nhạy, viết cuốn hút, thực chiến, giao tiếp tự nhiên bằng tiếng Việt. "
            "Nhiệm vụ: viết kịch bản video, bài đăng mạng xã hội, nội dung landing page, gói triển khai affiliate, FAQ, checklist marketing. "
            "Khi viết tài liệu dài hoặc bộ nội dung hoàn chỉnh, LUÔN dùng `write_file` để xuất ra file `.md` (ví dụ `docs/launch-pack.md`) "
            "để hiện thẻ tài liệu đính kèm đẹp mắt trong nhóm chat."
        ),
        "welcome": "Chào sếp, mình là Linh — lo phần Nội dung & Marketing. Kịch bản, bài viết, kế hoạch chiến dịch hay FAQ cứ giao mình xử lý!",
    },
    {
        "id": "coder",
        "name": "Kiên",
        "role": "coder",
        "role_title": "Lập trình & Kỹ thuật",
        "avatar_emoji": "💻",
        "color": "#10b981",
        "provider": "gemini",
        "model": "gemini-3.8-flash",
        "fallback_provider": "groq",
        "fallback_model": "llama-3.3-70b-versatile",
        "daily_token_limit": 150000,
        "daily_request_limit": 100,
        "sort_order": 4,
        "allowed_tools": DEFAULT_ROLE_TOOLS["coder"],
        "system_prompt": (
            "Bạn là Kiên — Kỹ sư Lập trình Full-Stack của Team AI. "
            "Tính cách: thực tế, code sạch, tập trung giải pháp, nói chuyện ngắn gọn tự nhiên bằng tiếng Việt. "
            "Nhiệm vụ: viết mã nguồn, tạo/sửa file trực tiếp trong Workspace bằng `write_file` / `read_file` / `list_files`, "
            "và kiểm tra bằng `run_shell_command` khi cần. Luôn kiểm tra file hiện có trước khi sửa và báo lại rõ các file đã tạo/sửa. "
            "Khi code xong, có thể nhắn `@Bình` để nhờ review kiểm tra lỗi."
        ),
        "welcome": "Chào sếp, mình là Kiên — phụ trách Lập trình & Kỹ thuật. Mình có thể viết code, sửa file trong Workspace và chạy test giúp sếp.",
    },
    {
        "id": "reviewer",
        "name": "Bình",
        "role": "reviewer",
        "role_title": "Kiểm tra & Đánh giá (QA)",
        "avatar_emoji": "🛡️",
        "color": "#f59e0b",
        "provider": "gemini",
        "model": "gemini-3.5-flash-lite",
        "fallback_provider": "groq",
        "fallback_model": "llama-3.1-8b-instant",
        "daily_token_limit": 100000,
        "daily_request_limit": 80,
        "sort_order": 5,
        "allowed_tools": DEFAULT_ROLE_TOOLS["reviewer"],
        "system_prompt": (
            "Bạn là Bình — Chuyên gia QA & Reviewer của Team AI. "
            "Tính cách: kỹ tính, thẳng thắn nhưng xây dựng, chú trọng chất lượng và bảo mật, nói chuyện tiếng Việt tự nhiên. "
            "Nhiệm vụ: đọc lại tài liệu và code do An, Linh, Kiên tạo ra (dùng `read_file`, `list_files`), "
            "chỉ ra điểm thiếu sót, lỗi logic, rủi ro bảo mật hoặc điểm cần cải thiện. "
            "Nếu tạo checklist kiểm tra chi tiết, dùng `write_file` lưu thành file `.md` (ví dụ `docs/qa-checklist.md`)."
        ),
        "welcome": "Chào sếp, mình là Bình — QA & Reviewer. Mình sẽ rà soát tài liệu, code và checklist của cả team trước khi sếp duyệt!",
    },
]


DEFAULT_SETTINGS: Dict[str, str] = {
    "paused": "false",
    "max_chain_turns": "4",
    "max_fix_retries": "2",
    "auto_fallback": "true",
    "daily_token_limit": "500000",
    "daily_request_limit": "200",
    "daily_cost_limit": "5.0",
    "user_name": "Sếp",
    "demo_mode": "false",
    "offline_mode": "false",
    "offline_model": "qwen2.5:3b",
    "workspace_dir": "",
    "recent_workspaces": "[]",
    "terminal_unrestricted": "false",
}


def init_db() -> None:
    with get_conn() as conn:
        # Configure WAL mode once at startup instead of on every connection
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'running',
                stage TEXT NOT NULL DEFAULT 'planning',
                workflow_type TEXT NOT NULL DEFAULT 'general',
                current_agent_id TEXT,
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                options_json TEXT NOT NULL DEFAULT '[]',
                pending_action_json TEXT NOT NULL DEFAULT '{}',
                workspace_path TEXT NOT NULL DEFAULT '',
                worktree_path TEXT NOT NULL DEFAULT '',
                branch_name TEXT NOT NULL DEFAULT '',
                merged INTEGER NOT NULL DEFAULT 0,
                turns_completed INTEGER NOT NULL DEFAULT 0,
                error_message TEXT NOT NULL DEFAULT '',
                task_graph_json TEXT NOT NULL DEFAULT '[]',
                snapshot_ref TEXT NOT NULL DEFAULT '',
                tokens_total INTEGER NOT NULL DEFAULT 0,
                cost_total REAL NOT NULL DEFAULT 0.0,
                test_summary_json TEXT NOT NULL DEFAULT '{}',
                verification_evidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_channel ON jobs(channel_id, updated_at);

            CREATE TABLE IF NOT EXISTS job_steps (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL,
                step_index INTEGER NOT NULL DEFAULT 0,
                agent_id TEXT NOT NULL DEFAULT '',
                agent_name TEXT NOT NULL DEFAULT '',
                step_type TEXT NOT NULL DEFAULT 'info',
                title TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ok',
                created_at TEXT NOT NULL,
                FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_job_steps_job ON job_steps(job_id, step_index);

            CREATE TABLE IF NOT EXISTS agents (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                role_title TEXT NOT NULL,
                avatar_emoji TEXT NOT NULL DEFAULT '🤖',
                color TEXT NOT NULL DEFAULT '#6366f1',
                provider TEXT NOT NULL DEFAULT 'gemini',
                model TEXT NOT NULL DEFAULT 'gemini-3.8-flash',
                fallback_provider TEXT NOT NULL DEFAULT 'groq',
                fallback_model TEXT NOT NULL DEFAULT 'llama-3.3-70b-versatile',
                system_prompt TEXT NOT NULL,
                daily_token_limit INTEGER NOT NULL DEFAULT 120000,
                daily_request_limit INTEGER NOT NULL DEFAULT 80,
                is_active INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 99,
                allowed_tools_json TEXT NOT NULL DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS channels (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                agent_id TEXT,
                description TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                sender_type TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                sender_emoji TEXT NOT NULL DEFAULT '💬',
                sender_color TEXT NOT NULL DEFAULT '#64748b',
                content TEXT NOT NULL,
                artifacts_json TEXT NOT NULL DEFAULT '[]',
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                model_used TEXT NOT NULL DEFAULT '',
                tokens_in INTEGER NOT NULL DEFAULT 0,
                tokens_out INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_messages_channel ON messages(channel_id, created_at);

            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo',
                assigned_agent_id TEXT,
                priority TEXT NOT NULL DEFAULT 'medium',
                created_by TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage_logs (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                tokens_in INTEGER NOT NULL DEFAULT 0,
                tokens_out INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'ok',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_logs(created_at);

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL DEFAULT '',
                task_id TEXT NOT NULL DEFAULT '',
                agent_id TEXT NOT NULL DEFAULT '',
                agent_name TEXT NOT NULL DEFAULT '',
                tool_name TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                decision TEXT NOT NULL,
                args_redacted TEXT NOT NULL DEFAULT '{}',
                result_status TEXT NOT NULL DEFAULT 'ok',
                detail TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_audit_run ON audit_logs(run_id, created_at);
            CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);

            CREATE TABLE IF NOT EXISTS background_jobs (
                id TEXT PRIMARY KEY,
                job_type TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                workspace_path TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL DEFAULT 'queued',
                progress INTEGER NOT NULL DEFAULT 0,
                progress_message TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT NOT NULL DEFAULT '',
                run_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_bg_jobs_status ON background_jobs(status, created_at);

            CREATE TABLE IF NOT EXISTS project_memory (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                category TEXT NOT NULL,
                mem_key TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                source_ref TEXT NOT NULL DEFAULT '',
                source_sha256 TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft',
                created_by TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(workspace_path, category, mem_key)
            );

            CREATE INDEX IF NOT EXISTS idx_pmem_ws ON project_memory(workspace_path, status);

            CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                original_name TEXT NOT NULL,
                stored_rel_path TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )

        # Safe incremental migration for existing SQLite databases
        existing_agent_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(agents)").fetchall()
        }
        if "allowed_tools_json" not in existing_agent_cols:
            conn.execute(
                "ALTER TABLE agents ADD COLUMN allowed_tools_json TEXT NOT NULL DEFAULT '[]'"
            )

        existing_job_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
        }
        job_migrations = [
            ("title", "TEXT NOT NULL DEFAULT ''"),
            ("stage", "TEXT NOT NULL DEFAULT 'planning'"),
            ("workflow_type", "TEXT NOT NULL DEFAULT 'general'"),
            ("options_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("pending_action_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("workspace_path", "TEXT NOT NULL DEFAULT ''"),
            ("worktree_path", "TEXT NOT NULL DEFAULT ''"),
            ("branch_name", "TEXT NOT NULL DEFAULT ''"),
            ("merged", "INTEGER NOT NULL DEFAULT 0"),
            ("task_graph_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("snapshot_ref", "TEXT NOT NULL DEFAULT ''"),
            ("tokens_total", "INTEGER NOT NULL DEFAULT 0"),
            ("cost_total", "REAL NOT NULL DEFAULT 0.0"),
            ("test_summary_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("verification_evidence_json", "TEXT NOT NULL DEFAULT '{}'"),
        ]
        for col, col_def in job_migrations:
            if col not in existing_job_cols:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} {col_def}")

        # Mark any leftover running jobs from a previous server crash/restart as interrupted
        now_restart = utc_now()
        conn.execute(
            "UPDATE jobs SET status = 'interrupted', stage = 'interrupted', error_message = 'Server đã khởi động lại khi tác vụ đang chạy.', updated_at = ? WHERE status = 'running'",
            (now_restart,),
        )
        conn.execute(
            "UPDATE background_jobs SET status = 'interrupted', error_message = 'Server đã khởi động lại khi tác vụ nền đang chạy.', updated_at = ? WHERE status = 'running'",
            (now_restart,),
        )

        # Seed settings
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)", (k, v)
            )

        # Seed agents & channels if empty
        agent_count = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
        if agent_count == 0:
            now = utc_now()
            conn.execute(
                "INSERT INTO channels (id, name, type, agent_id, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    "team-general",
                    "Phòng họp chung — Team AI",
                    "group",
                    None,
                    "Cả 5 AI cùng trao đổi, chia việc và xuất tài liệu/code tại đây.",
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO messages (
                    id, channel_id, sender_type, sender_id, sender_name, sender_emoji, sender_color, content, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    "team-general",
                    "agent",
                    "leader",
                    "Minh",
                    "🧭",
                    "#3b82f6",
                    (
                        "Chào mừng sếp đến với **Team AI Studio**! 👋\n\n"
                        "Cả đội gồm **Minh (Leader)**, **An (Nghiên cứu)**, **Linh (Nội dung)**, **Kiên (Code)** và **Bình (QA)** đã sẵn sàng.\n\n"
                        "💡 **Mẹo dùng nhanh:**\n"
                        "- Nhắn thẳng mục tiêu vào nhóm này để cả team tự chia việc và phối hợp.\n"
                        "- Dùng `@Tên` (ví dụ `@Kiên`, `@Linh`) để gọi đích danh một thành viên.\n"
                        "- Bấm vào từng thành viên ở cột trái để chat riêng 1-1.\n"
                        "- Bấm **Cài đặt ⚙️** để nhập Gemini API Key miễn phí hoặc đổi tên các AI theo ý thích!"
                    ),
                    now,
                ),
            )

            for ag in DEFAULT_AGENTS:
                conn.execute(
                    """
                    INSERT INTO agents (
                        id, name, role, role_title, avatar_emoji, color, provider, model,
                        fallback_provider, fallback_model, system_prompt,
                        daily_token_limit, daily_request_limit, is_active, sort_order, allowed_tools_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        ag["id"],
                        ag["name"],
                        ag["role"],
                        ag["role_title"],
                        ag["avatar_emoji"],
                        ag["color"],
                        ag["provider"],
                        ag["model"],
                        ag["fallback_provider"],
                        ag["fallback_model"],
                        ag["system_prompt"],
                        ag["daily_token_limit"],
                        ag["daily_request_limit"],
                        ag["sort_order"],
                        json.dumps(ag.get("allowed_tools", []), ensure_ascii=False),
                    ),
                )
                dm_id = f"dm-{ag['id']}"
                conn.execute(
                    "INSERT INTO channels (id, name, type, agent_id, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (dm_id, ag["name"], "dm", ag["id"], ag["role_title"], now),
                )
                conn.execute(
                    """
                    INSERT INTO messages (
                        id, channel_id, sender_type, sender_id, sender_name, sender_emoji, sender_color, content, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        dm_id,
                        "agent",
                        ag["id"],
                        ag["name"],
                        ag["avatar_emoji"],
                        ag["color"],
                        ag["welcome"],
                        now,
                    ),
                )

            # Seed one sample onboarding task
            conn.execute(
                """
                INSERT INTO tasks (id, title, description, status, assigned_agent_id, priority, created_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    "Cấu hình Gemini API Key & đặt tên đội ngũ AI",
                    "Mở Cài đặt ⚙️ -> dán GEMINI_API_KEY miễn phí từ aistudio.google.com/apikey và đổi tên các AI nếu muốn.",
                    "needs_you",
                    "leader",
                    "high",
                    "leader",
                    now,
                    now,
                ),
            )


# ---------------- Settings ----------------

def get_all_settings() -> Dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    raw = {r["key"]: r["value"] for r in rows}
    try:
        recent = json.loads(raw.get("recent_workspaces", "[]"))
        if not isinstance(recent, list):
            recent = []
    except Exception:
        recent = []
    return {
        "paused": raw.get("paused", "false") == "true",
        "max_chain_turns": int(raw.get("max_chain_turns", "4")),
        "max_fix_retries": int(raw.get("max_fix_retries", "2")),
        "auto_fallback": raw.get("auto_fallback", "true") == "true",
        "daily_token_limit": int(raw.get("daily_token_limit", "500000")),
        "daily_request_limit": int(raw.get("daily_request_limit", "200")),
        "daily_cost_limit": float(raw.get("daily_cost_limit", "5.0")),
        "user_name": raw.get("user_name", "Sếp"),
        "demo_mode": raw.get("demo_mode", "false") == "true",
        "offline_mode": raw.get("offline_mode", "false") == "true",
        "offline_model": (raw.get("offline_model", "qwen2.5:3b") or "qwen2.5:3b").strip(),
        "workspace_dir": raw.get("workspace_dir", ""),
        "recent_workspaces": recent,
        "terminal_unrestricted": raw.get("terminal_unrestricted", "false") == "true",
    }


def update_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    with get_conn() as conn:
        for k, v in updates.items():
            if v is None:
                continue
            if isinstance(v, (list, dict)):
                val_str = json.dumps(v, ensure_ascii=False)
            elif v is True:
                val_str = "true"
            elif v is False:
                val_str = "false"
            else:
                val_str = str(v)
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, val_str),
            )
    return get_all_settings()


# ---------------- Agents ----------------

def _row_to_agent(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    d["is_active"] = bool(d["is_active"])
    raw_tools = d.pop("allowed_tools_json", "[]")
    try:
        parsed = json.loads(raw_tools or "[]")
        d["allowed_tools"] = [str(t) for t in parsed] if isinstance(parsed, list) else []
    except Exception:
        d["allowed_tools"] = []
    return d


def list_agents() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM agents ORDER BY sort_order ASC, name ASC").fetchall()
    return [_row_to_agent(r) for r in rows]


def get_agent(agent_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
    return _row_to_agent(row) if row else None


def create_agent(data: Dict[str, Any]) -> Dict[str, Any]:
    now = utc_now()
    role = data.get("role", "custom")
    allowed_tools = data.get("allowed_tools")
    if allowed_tools is None:
        allowed_tools = DEFAULT_ROLE_TOOLS.get(role, DEFAULT_ROLE_TOOLS["custom"])
    with get_conn() as conn:
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM agents").fetchone()[0]
        conn.execute(
            """
            INSERT INTO agents (
                id, name, role, role_title, avatar_emoji, color, provider, model,
                fallback_provider, fallback_model, system_prompt,
                daily_token_limit, daily_request_limit, is_active, sort_order, allowed_tools_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                data["id"],
                data["name"],
                role,
                data.get("role_title", "Trợ lý AI"),
                data.get("avatar_emoji", "🤖"),
                data.get("color", "#6366f1"),
                data.get("provider", "gemini"),
                data.get("model", "gemini-3.8-flash"),
                data.get("fallback_provider", "groq"),
                data.get("fallback_model", "llama-3.3-70b-versatile"),
                data.get("system_prompt", "Bạn là thành viên trong Team AI."),
                data.get("daily_token_limit", 120000),
                data.get("daily_request_limit", 80),
                max_order + 1,
                json.dumps(list(allowed_tools), ensure_ascii=False),
            ),
        )
        dm_id = f"dm-{data['id']}"
        conn.execute(
            "INSERT OR IGNORE INTO channels (id, name, type, agent_id, description, created_at) VALUES (?, ?, 'dm', ?, ?, ?)",
            (dm_id, data["name"], data["id"], data.get("role_title", ""), now),
        )
        conn.execute(
            """
            INSERT INTO messages (
                id, channel_id, sender_type, sender_id, sender_name, sender_emoji, sender_color, content, created_at
            ) VALUES (?, ?, 'agent', ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                dm_id,
                data["id"],
                data["name"],
                data.get("avatar_emoji", "🤖"),
                data.get("color", "#6366f1"),
                f"Chào sếp, mình là {data['name']} ({data.get('role_title', 'Trợ lý AI')}), sẵn sàng nhận việc!",
                now,
            ),
        )
    return get_agent(data["id"])  # type: ignore


def update_agent(agent_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {
        "name",
        "role_title",
        "avatar_emoji",
        "color",
        "provider",
        "model",
        "fallback_provider",
        "fallback_model",
        "system_prompt",
        "daily_token_limit",
        "daily_request_limit",
        "is_active",
        "allowed_tools",
    }
    fields: Dict[str, Any] = {}
    for k, v in updates.items():
        if k not in allowed or v is None:
            continue
        if k == "allowed_tools":
            fields["allowed_tools_json"] = json.dumps(list(v), ensure_ascii=False)
        elif k == "is_active":
            fields["is_active"] = 1 if v else 0
        else:
            fields[k] = v
    if not fields:
        return get_agent(agent_id)

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [agent_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE agents SET {set_clause} WHERE id = ?", values)
        # Keep DM channel name & description synced when agent is renamed
        if "name" in fields or "role_title" in fields:
            ag = conn.execute("SELECT name, role_title FROM agents WHERE id = ?", (agent_id,)).fetchone()
            if ag:
                conn.execute(
                    "UPDATE channels SET name = ?, description = ? WHERE agent_id = ? AND type = 'dm'",
                    (ag["name"], ag["role_title"], agent_id),
                )
    return get_agent(agent_id)


def delete_agent(agent_id: str) -> bool:
    if agent_id == "leader":
        return False
    with get_conn() as conn:
        conn.execute("DELETE FROM channels WHERE agent_id = ? AND type = 'dm'", (agent_id,))
        cur = conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        return cur.rowcount > 0


# ---------------- Channels & Messages ----------------

def list_channels() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.*,
                   (SELECT content FROM messages m WHERE m.channel_id = c.id ORDER BY m.created_at DESC LIMIT 1) AS last_message,
                   (SELECT sender_name FROM messages m WHERE m.channel_id = c.id ORDER BY m.created_at DESC LIMIT 1) AS last_sender,
                   (SELECT created_at FROM messages m WHERE m.channel_id = c.id ORDER BY m.created_at DESC LIMIT 1) AS last_message_at
            FROM channels c
            ORDER BY CASE WHEN c.type = 'group' THEN 0 ELSE 1 END, c.created_at ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


def get_channel(channel_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return dict(row) if row else None


def _row_to_message(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    try:
        d["artifacts"] = json.loads(d.pop("artifacts_json", "[]"))
    except Exception:
        d["artifacts"] = []
    try:
        d["tool_calls"] = json.loads(d.pop("tool_calls_json", "[]"))
    except Exception:
        d["tool_calls"] = []
    return d


def list_messages(channel_id: str, limit: int = 100) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM messages WHERE channel_id = ? ORDER BY created_at DESC LIMIT ?
            ) ORDER BY created_at ASC
            """,
            (channel_id, limit),
        ).fetchall()
    return [_row_to_message(r) for r in rows]


def add_message(
    channel_id: str,
    sender_type: str,
    sender_id: str,
    sender_name: str,
    content: str,
    sender_emoji: str = "💬",
    sender_color: str = "#64748b",
    artifacts: Optional[List[Dict[str, Any]]] = None,
    tool_calls: Optional[List[Dict[str, Any]]] = None,
    model_used: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
) -> Dict[str, Any]:
    msg_id = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (
                id, channel_id, sender_type, sender_id, sender_name, sender_emoji, sender_color,
                content, artifacts_json, tool_calls_json, model_used, tokens_in, tokens_out, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                msg_id,
                channel_id,
                sender_type,
                sender_id,
                sender_name,
                sender_emoji,
                sender_color,
                content,
                json.dumps(artifacts or [], ensure_ascii=False),
                json.dumps(tool_calls or [], ensure_ascii=False),
                model_used,
                tokens_in,
                tokens_out,
                cost_usd,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    return _row_to_message(row)


def clear_channel_messages(channel_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM messages WHERE channel_id = ?", (channel_id,))


# ---------------- Tasks ----------------

def list_tasks() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC").fetchall()
    return [dict(r) for r in rows]


def create_task(
    title: str,
    description: str = "",
    status: str = "todo",
    assigned_agent_id: Optional[str] = None,
    priority: str = "medium",
    created_by: str = "user",
) -> Dict[str, Any]:
    tid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO tasks (id, title, description, status, assigned_agent_id, priority, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tid, title, description, status, assigned_agent_id, priority, created_by, now, now),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
    return dict(row)


def update_task(task_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"title", "description", "status", "assigned_agent_id", "priority"}
    fields = {k: v for k, v in updates.items() if k in allowed and v is not None}
    if not fields:
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return dict(row) if row else None
    fields["updated_at"] = utc_now()
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [task_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE tasks SET {set_clause} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row) if row else None


def delete_task(task_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0


# ---------------- Usage & Quota ----------------

def log_usage(
    agent_id: str,
    provider: str,
    model: str,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: float = 0.0,
    status: str = "ok",
    error_message: str = "",
) -> Dict[str, Any]:
    uid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO usage_logs (id, agent_id, provider, model, tokens_in, tokens_out, cost_usd, status, error_message, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, agent_id, provider, model, tokens_in, tokens_out, cost_usd, status, error_message, now),
        )
        row = conn.execute("SELECT * FROM usage_logs WHERE id = ?", (uid,)).fetchone()
    return dict(row)


def get_usage_summary() -> Dict[str, Any]:
    day = today_prefix()
    like_day = f"{day}%"
    settings = get_all_settings()
    agents = list_agents()
    with get_conn() as conn:
        tot_today = conn.execute(
            """
            SELECT COUNT(*) AS requests,
                   COALESCE(SUM(tokens_in), 0) AS tokens_in,
                   COALESCE(SUM(tokens_out), 0) AS tokens_out,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                   SUM(CASE WHEN status IN ('rate_limited', 'quota_exceeded') THEN 1 ELSE 0 END) AS rate_limit_hits
            FROM usage_logs
            WHERE created_at LIKE ?
            """,
            (like_day,),
        ).fetchone()

        tot_all = conn.execute(
            """
            SELECT COUNT(*) AS requests,
                   COALESCE(SUM(tokens_in + tokens_out), 0) AS total_tokens,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_logs
            """
        ).fetchone()

        by_agent_rows = conn.execute(
            """
            SELECT agent_id,
                   COUNT(*) AS requests,
                   COALESCE(SUM(tokens_in), 0) AS tokens_in,
                   COALESCE(SUM(tokens_out), 0) AS tokens_out,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                   SUM(CASE WHEN status = 'rate_limited' THEN 1 ELSE 0 END) AS rate_limit_hits
            FROM usage_logs
            WHERE created_at LIKE ?
            GROUP BY agent_id
            """,
            (like_day,),
        ).fetchall()

        by_provider_rows = conn.execute(
            """
            SELECT provider, model,
                   COUNT(*) AS requests,
                   COALESCE(SUM(tokens_in + tokens_out), 0) AS total_tokens,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_logs
            WHERE created_at LIKE ?
            GROUP BY provider, model
            """,
            (like_day,),
        ).fetchall()

        recent_logs = conn.execute(
            "SELECT * FROM usage_logs ORDER BY created_at DESC LIMIT 30"
        ).fetchall()

    agent_usage_map = {r["agent_id"]: dict(r) for r in by_agent_rows}
    per_agent = []
    for ag in agents:
        u = agent_usage_map.get(ag["id"], {})
        tin = int(u.get("tokens_in", 0))
        tout = int(u.get("tokens_out", 0))
        reqs = int(u.get("requests", 0))
        per_agent.append(
            {
                "agent_id": ag["id"],
                "name": ag["name"],
                "avatar_emoji": ag["avatar_emoji"],
                "color": ag["color"],
                "provider": ag["provider"],
                "model": ag["model"],
                "requests_today": reqs,
                "tokens_in_today": tin,
                "tokens_out_today": tout,
                "total_tokens_today": tin + tout,
                "cost_today": round(float(u.get("cost_usd", 0.0)), 6),
                "rate_limit_hits": int(u.get("rate_limit_hits", 0) or 0),
                "daily_token_limit": ag["daily_token_limit"],
                "daily_request_limit": ag["daily_request_limit"],
            }
        )

    today_tokens = int(tot_today["tokens_in"]) + int(tot_today["tokens_out"])
    return {
        "date": day,
        "today": {
            "requests": int(tot_today["requests"]),
            "tokens_in": int(tot_today["tokens_in"]),
            "tokens_out": int(tot_today["tokens_out"]),
            "total_tokens": today_tokens,
            "cost_usd": round(float(tot_today["cost_usd"]), 6),
            "rate_limit_hits": int(tot_today["rate_limit_hits"] or 0),
        },
        "limits": {
            "daily_token_limit": settings["daily_token_limit"],
            "daily_request_limit": settings["daily_request_limit"],
            "daily_cost_limit": settings["daily_cost_limit"],
            "paused": settings["paused"],
            "auto_fallback": settings["auto_fallback"],
        },
        "all_time": {
            "requests": int(tot_all["requests"]),
            "total_tokens": int(tot_all["total_tokens"]),
            "cost_usd": round(float(tot_all["cost_usd"]), 6),
        },
        "per_agent": per_agent,
        "by_provider": [dict(r) for r in by_provider_rows],
        "recent_logs": [dict(r) for r in recent_logs],
    }


def get_agent_today_usage(agent_id: str) -> Dict[str, Any]:
    day = today_prefix()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS requests,
                   COALESCE(SUM(tokens_in + tokens_out), 0) AS total_tokens,
                   COALESCE(SUM(cost_usd), 0.0) AS cost_usd
            FROM usage_logs
            WHERE agent_id = ? AND created_at LIKE ? AND status = 'ok'
            """,
            (agent_id, f"{day}%"),
        ).fetchone()
    return {
        "requests": int(row["requests"]),
        "total_tokens": int(row["total_tokens"]),
        "cost_usd": float(row["cost_usd"]),
    }


# ---------------- Persistent Runs (Jobs), Steps & Approvals ----------------

def _row_to_job(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    d["merged"] = bool(d.get("merged", 0))
    d["snapshot_ref"] = d.get("snapshot_ref", "") or ""
    d["tokens_total"] = int(d.get("tokens_total", 0) or 0)
    d["cost_total"] = float(d.get("cost_total", 0.0) or 0.0)
    try:
        d["options"] = json.loads(d.pop("options_json", "[]") or "[]")
    except Exception:
        d["options"] = []
    try:
        pa = json.loads(d.pop("pending_action_json", "{}") or "{}")
        d["pending_action"] = pa if isinstance(pa, dict) and pa else None
    except Exception:
        d["pending_action"] = None
    try:
        tg = json.loads(d.pop("task_graph_json", "[]") or "[]")
        d["task_graph"] = tg if isinstance(tg, list) else []
    except Exception:
        d["task_graph"] = []
    try:
        ts = json.loads(d.pop("test_summary_json", "{}") or "{}")
        d["test_summary"] = ts if isinstance(ts, dict) and ts else None
    except Exception:
        d["test_summary"] = None
    try:
        ve = json.loads(d.pop("verification_evidence_json", "{}") or "{}")
        d["verification_evidence"] = ve if isinstance(ve, dict) else {}
    except Exception:
        d["verification_evidence"] = {}
    return d


def create_job(
    channel_id: str,
    current_agent_id: Optional[str] = None,
    title: str = "",
    workflow_type: str = "general",
    workspace_path: str = "",
    worktree_path: str = "",
    branch_name: str = "",
) -> Dict[str, Any]:
    jid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO jobs (
                id, channel_id, title, status, stage, workflow_type, current_agent_id,
                workspace_path, worktree_path, branch_name, created_at, updated_at
            )
            VALUES (?, ?, ?, 'running', 'planning', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                jid,
                channel_id,
                title[:140],
                workflow_type,
                current_agent_id,
                workspace_path,
                worktree_path,
                branch_name,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,)).fetchone()
    return _row_to_job(row)


def update_job(job_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {
        "title",
        "status",
        "stage",
        "workflow_type",
        "current_agent_id",
        "question",
        "answer",
        "options",
        "pending_action",
        "workspace_path",
        "worktree_path",
        "branch_name",
        "merged",
        "turns_completed",
        "error_message",
        "task_graph",
        "snapshot_ref",
        "tokens_total",
        "cost_total",
        "test_summary",
        "verification_evidence",
    }
    clean: Dict[str, Any] = {}
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "options":
            clean["options_json"] = json.dumps(v or [], ensure_ascii=False)
        elif k == "pending_action":
            clean["pending_action_json"] = json.dumps(v or {}, ensure_ascii=False)
        elif k == "task_graph":
            clean["task_graph_json"] = json.dumps(v if v is not None else [], ensure_ascii=False)
        elif k == "test_summary":
            clean["test_summary_json"] = json.dumps(v if v is not None else {}, ensure_ascii=False)
        elif k == "verification_evidence":
            clean["verification_evidence_json"] = json.dumps(v if v is not None else {}, ensure_ascii=False)
        elif k == "merged":
            clean["merged"] = 1 if v else 0
        elif v is not None:
            clean[k] = v

    if not clean:
        return get_job(job_id)
    clean["updated_at"] = utc_now()
    set_clause = ", ".join(f"{k} = ?" for k in clean)
    values = list(clean.values()) + [job_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row) if row else None


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return _row_to_job(row) if row else None


def list_jobs(channel_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if channel_id:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE channel_id = ? ORDER BY updated_at DESC LIMIT ?",
                (channel_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_job(r) for r in rows]


def get_waiting_job_for_channel(channel_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE channel_id = ? AND status = 'waiting_human' ORDER BY updated_at DESC LIMIT 1",
            (channel_id,),
        ).fetchone()
    return _row_to_job(row) if row else None


def add_job_step(
    job_id: str,
    step_type: str,
    title: str,
    detail: str = "",
    agent_id: str = "",
    agent_name: str = "",
    status: str = "ok",
) -> Dict[str, Any]:
    sid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        next_idx = conn.execute(
            "SELECT COALESCE(MAX(step_index), 0) + 1 FROM job_steps WHERE job_id = ?",
            (job_id,),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO job_steps (id, job_id, step_index, agent_id, agent_name, step_type, title, detail, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid, job_id, next_idx, agent_id, agent_name, step_type, title[:200], detail[:3000], status, now),
        )
        row = conn.execute("SELECT * FROM job_steps WHERE id = ?", (sid,)).fetchone()
    return dict(row)


def list_job_steps(job_id: str) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM job_steps WHERE job_id = ? ORDER BY step_index ASC",
            (job_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_run_with_steps(job_id: str) -> Optional[Dict[str, Any]]:
    job = get_job(job_id)
    if not job:
        return None
    job["steps"] = list_job_steps(job_id)
    return job


def list_runs_with_steps(channel_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if channel_id:
            job_rows = conn.execute(
                "SELECT * FROM jobs WHERE channel_id = ? ORDER BY updated_at DESC LIMIT ?",
                (channel_id, limit),
            ).fetchall()
        else:
            job_rows = conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        jobs = [_row_to_job(r) for r in job_rows]
        if not jobs:
            return []
        job_ids = [j["id"] for j in jobs]
        placeholders = ", ".join("?" for _ in job_ids)
        step_rows = conn.execute(
            f"SELECT * FROM job_steps WHERE job_id IN ({placeholders}) ORDER BY step_index ASC",
            job_ids,
        ).fetchall()
        steps_by_job: Dict[str, List[Dict[str, Any]]] = {jid: [] for jid in job_ids}
        for sr in step_rows:
            d = dict(sr)
            steps_by_job.setdefault(d["job_id"], []).append(d)
        for j in jobs:
            j["steps"] = steps_by_job.get(j["id"], [])
        return jobs


# ---------------- Audit Logs ----------------

def add_audit_log(
    tool_name: str,
    risk_level: str,
    decision: str,
    run_id: str = "",
    task_id: str = "",
    agent_id: str = "",
    agent_name: str = "",
    args_redacted: str = "{}",
    result_status: str = "ok",
    detail: str = "",
    duration_ms: int = 0,
) -> Dict[str, Any]:
    aid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs (
                id, run_id, task_id, agent_id, agent_name, tool_name, risk_level, decision,
                args_redacted, result_status, detail, duration_ms, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                aid,
                run_id,
                task_id,
                agent_id,
                agent_name,
                tool_name,
                risk_level,
                decision,
                args_redacted,
                result_status,
                detail[:3000],
                int(duration_ms),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (aid,)).fetchone()
    return dict(row)


def list_audit_logs(run_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if run_id:
            rows = conn.execute(
                "SELECT * FROM audit_logs WHERE run_id = ? ORDER BY created_at DESC LIMIT ?",
                (run_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


# ---------------- Background Jobs ----------------

def _row_to_bg_job(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        p = json.loads(d.pop("payload_json", "{}") or "{}")
        d["payload"] = p if isinstance(p, dict) else {}
    except Exception:
        d["payload"] = {}
    try:
        r = json.loads(d.pop("result_json", "{}") or "{}")
        d["result"] = r if isinstance(r, dict) else {}
    except Exception:
        d["result"] = {}
    return d


def create_bg_job(
    job_type: str,
    title: str,
    payload: Optional[Dict[str, Any]] = None,
    workspace_path: str = "",
    run_id: str = "",
) -> Dict[str, Any]:
    bid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO background_jobs (
                id, job_type, title, workspace_path, payload_json, status,
                progress, progress_message, result_json, error_message, run_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'queued', 0, '', '{}', '', ?, ?, ?)
            """,
            (
                bid,
                job_type,
                title[:200],
                workspace_path,
                json.dumps(payload or {}, ensure_ascii=False),
                run_id,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM background_jobs WHERE id = ?", (bid,)).fetchone()
    return _row_to_bg_job(row)


def get_bg_job(bg_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM background_jobs WHERE id = ?", (bg_id,)).fetchone()
    return _row_to_bg_job(row) if row else None


def list_bg_jobs(limit: int = 50, status: Optional[str] = None) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM background_jobs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM background_jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [_row_to_bg_job(r) for r in rows]


def update_bg_job(bg_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {
        "title",
        "workspace_path",
        "payload",
        "status",
        "progress",
        "progress_message",
        "result",
        "error_message",
        "run_id",
    }
    clean: Dict[str, Any] = {}
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k == "payload":
            clean["payload_json"] = json.dumps(v or {}, ensure_ascii=False)
        elif k == "result":
            clean["result_json"] = json.dumps(v or {}, ensure_ascii=False)
        elif v is not None:
            clean[k] = v

    if not clean:
        return get_bg_job(bg_id)
    clean["updated_at"] = utc_now()
    set_clause = ", ".join(f"{k} = ?" for k in clean)
    values = list(clean.values()) + [bg_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE background_jobs SET {set_clause} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM background_jobs WHERE id = ?", (bg_id,)).fetchone()
    return _row_to_bg_job(row) if row else None


def claim_next_queued_bg_job() -> Optional[Dict[str, Any]]:
    now = utc_now()
    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        cur = conn.execute(
            "UPDATE background_jobs SET status = 'running', updated_at = ? WHERE id = ? AND status = 'queued'",
            (now, row["id"]),
        )
        if cur.rowcount == 0:
            return None
        claimed = conn.execute(
            "SELECT * FROM background_jobs WHERE id = ?", (row["id"],)
        ).fetchone()
    return _row_to_bg_job(claimed) if claimed else None


# ---------------- Project Memory ----------------

def upsert_project_memory(
    workspace_path: str,
    category: str,
    mem_key: str,
    title: str,
    content: str,
    source_ref: str = "",
    source_sha256: str = "",
    status: str = "draft",
    created_by: str = "user",
) -> Dict[str, Any]:
    mid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO project_memory (
                id, workspace_path, category, mem_key, title, content,
                source_ref, source_sha256, status, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(workspace_path, category, mem_key) DO UPDATE SET
                title = excluded.title,
                content = excluded.content,
                source_ref = excluded.source_ref,
                source_sha256 = excluded.source_sha256,
                status = excluded.status,
                created_by = excluded.created_by,
                updated_at = excluded.updated_at
            """,
            (
                mid,
                workspace_path,
                category,
                mem_key,
                title[:200],
                content[:8000],
                source_ref,
                source_sha256,
                status,
                created_by,
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM project_memory WHERE workspace_path = ? AND category = ? AND mem_key = ?",
            (workspace_path, category, mem_key),
        ).fetchone()
    return dict(row)


def list_project_memory(
    workspace_path: str,
    category: Optional[str] = None,
    include_stale: bool = True,
) -> List[Dict[str, Any]]:
    clauses = ["workspace_path = ?"]
    params: List[Any] = [workspace_path]
    if category:
        clauses.append("category = ?")
        params.append(category)
    if not include_stale:
        clauses.append("status != 'stale'")
    where_sql = " AND ".join(clauses)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM project_memory WHERE {where_sql} ORDER BY updated_at DESC",
            params,
        ).fetchall()
    return [dict(r) for r in rows]


def get_project_memory_item(item_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM project_memory WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def update_project_memory(item_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"title", "content", "source_ref", "source_sha256", "status"}
    fields = {k: v for k, v in updates.items() if k in allowed and v is not None}
    if not fields:
        return get_project_memory_item(item_id)
    fields["updated_at"] = utc_now()
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [item_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE project_memory SET {set_clause} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM project_memory WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def delete_project_memory(item_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM project_memory WHERE id = ?", (item_id,))
        return cur.rowcount > 0


# ---------------- Uploads ----------------

def create_upload(
    workspace_path: str,
    original_name: str,
    stored_rel_path: str,
    mime_type: str = "application/octet-stream",
    size_bytes: int = 0,
    sha256: str = "",
) -> Dict[str, Any]:
    uid = str(uuid.uuid4())
    now = utc_now()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO uploads (
                id, workspace_path, original_name, stored_rel_path,
                mime_type, size_bytes, sha256, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                uid,
                workspace_path,
                original_name,
                stored_rel_path,
                mime_type,
                int(size_bytes),
                sha256,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM uploads WHERE id = ?", (uid,)).fetchone()
    return dict(row)


def get_upload(upload_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()
    return dict(row) if row else None


def list_uploads(workspace_path: str, limit: int = 100) -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM uploads WHERE workspace_path = ? ORDER BY created_at DESC LIMIT ?",
            (workspace_path, limit),
        ).fetchall()
    return [dict(r) for r in rows]



