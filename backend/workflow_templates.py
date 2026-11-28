import json
import sqlite3
import uuid
from typing import Any, Dict, List, Optional

from backend import database as db

_BUILTIN_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "tpl-code-test-review",
        "name": "Code → Test → Review",
        "description": "Định vị bằng grep_search, sửa bằng edit_file (SHA-256), chạy run_tests và giao QA review diff.",
        "workflow_type": "bugfix",
        "use_worktree": True,
        "category": "engineering",
        "steps": [
            "Định vị file và hàm liên quan bằng `grep_search` / `read_file`",
            "Sửa code tối thiểu, an toàn bằng `edit_file` kèm kiểm tra SHA-256",
            "Chạy kiểm thử tự động bằng `run_tests` và xác minh kết quả",
            "Giao QA kiểm tra diff, edge-case và tóm tắt thay đổi",
        ],
        "prompt_template": (
            "Thực hiện quy trình Code → Test → Review cho mục tiêu: {goal}\n"
            "Yêu cầu kỹ thuật: định vị chính xác bằng `grep_search`, chỉnh sửa bằng `edit_file` "
            "(đảm bảo khớp SHA-256), chạy `run_tests` xác minh pass toàn bộ trước khi chốt, "
            "và rà soát lại git diff để đảm bảo không phát sinh lỗi hồi quy."
        ),
    },
    {
        "id": "tpl-docs-rag-report",
        "name": "Tài liệu → RAG → Báo cáo Word",
        "description": "Tìm kiếm search_knowledge + đọc read_document, tổng hợp có trích dẫn và xuất .docx bằng export_docx_report.",
        "workflow_type": "research",
        "use_worktree": False,
        "category": "research",
        "steps": [
            "Truy vấn kho tri thức dự án bằng `search_knowledge`",
            "Đọc chi tiết tài liệu nguồn bằng `read_document` để kiểm chứng số liệu",
            "Tổng hợp nội dung có cấu trúc và trích dẫn rõ nguồn tài liệu",
            "Xuất báo cáo Word chuyên nghiệp `.docx` bằng `export_docx_report`",
        ],
        "prompt_template": (
            "Thực hiện quy trình Tài liệu → RAG → Báo cáo Word cho mục tiêu: {goal}\n"
            "Yêu cầu: tìm kiếm ngữ nghĩa qua `search_knowledge`, đối chiếu nội dung gốc qua `read_document`, "
            "trích dẫn nguồn đầy đủ, trung thực và xuất tệp báo cáo `.docx` hoàn chỉnh bằng `export_docx_report`."
        ),
    },
    {
        "id": "tpl-dataset-profile-chart",
        "name": "Dataset → Profile → DuckDB SQL → Biểu đồ",
        "description": "Gọi profile_dataset, chạy query_dataset_sql, viết script vẽ biểu đồ và đề xuất chạy run_data_script.",
        "workflow_type": "research",
        "use_worktree": False,
        "category": "data",
        "steps": [
            "Khám phá schema và chất lượng dữ liệu bằng `profile_dataset`",
            "Truy vấn và tổng hợp chỉ số bằng `query_dataset_sql` (DuckDB)",
            "Viết script Python tạo biểu đồ trực quan lưu ra file ảnh",
            "Đề xuất hoặc thực thi kiểm chứng qua `run_data_script` và rút ra insight",
        ],
        "prompt_template": (
            "Thực hiện quy trình phân tích dữ liệu Dataset → Profile → DuckDB SQL → Biểu đồ cho mục tiêu: {goal}\n"
            "Yêu cầu: dùng `profile_dataset` kiểm tra cột và dữ liệu thiếu, truy vấn phân tích bằng `query_dataset_sql`, "
            "viết script vẽ biểu đồ sạch đẹp và đề xuất chạy `run_data_script` để xuất kết quả trực quan."
        ),
    },
    {
        "id": "tpl-ui-screenshot-fix",
        "name": "Ảnh chụp lỗi UI (Vision) → Sửa giao diện",
        "description": "Phân tích ảnh chụp màn hình đính kèm, định vị file giao diện, sửa tối thiểu và kiểm tra build/test.",
        "workflow_type": "bugfix",
        "use_worktree": True,
        "category": "engineering",
        "steps": [
            "Phân tích chi tiết lỗi hiển thị/bố cục từ ảnh chụp màn hình đính kèm",
            "Định vị component/CSS liên quan trong `frontend/` bằng `grep_search`",
            "Sửa giao diện tối thiểu, đúng design system và kiểm tra responsive",
            "Chạy build/test xác minh giao diện không lỗi cú pháp hay hồi quy",
        ],
        "prompt_template": (
            "Thực hiện quy trình Ảnh chụp lỗi UI (Vision) → Sửa giao diện cho mục tiêu: {goal}\n"
            "Yêu cầu: đối chiếu ảnh chụp lỗi đính kèm, xác định chính xác component và style gây lỗi, "
            "chỉnh sửa gọn gàng giữ nguyên ngôn ngữ thiết kế hiện có và kiểm tra build/test sau khi sửa."
        ),
    },
    {
        "id": "tpl-media-pack",
        "name": "Kịch bản → Tạo ảnh minh họa & Giọng đọc TTS",
        "description": "Soạn kịch bản ngắn gọn, gọi generate_image (Nano Banana 2.1) / transform_image và generate_speech_tts lưu vào assets/.",
        "workflow_type": "campaign",
        "use_worktree": False,
        "category": "media",
        "steps": [
            "Soạn kịch bản ngắn gọn, súc tích kèm mô tả khung hình và lời thoại",
            "Tạo hoặc biến đổi ảnh minh họa bằng `generate_image` / `transform_image`",
            "Tạo tệp âm thanh giọng đọc bằng `generate_speech_tts`",
            "Kiểm tra toàn bộ tệp đầu ra đã lưu gọn trong `assets/` và tổng hợp bàn giao",
        ],
        "prompt_template": (
            "Thực hiện quy trình Kịch bản → Tạo ảnh minh họa & Giọng đọc TTS cho mục tiêu: {goal}\n"
            "Yêu cầu: soạn kịch bản ngắn gọn rõ nhịp, tạo ảnh minh họa bằng `generate_image` (Nano Banana 2.1) "
            "hoặc `transform_image`, tạo audio giọng đọc bằng `generate_speech_tts`, và lưu toàn bộ sản phẩm vào `assets/`."
        ),
    },
    {
        "id": "tpl-etl-kpi-autoreport",
        "name": "ETL Đa nguồn → SQL KPI → Auto-Report định kỳ",
        "description": "Thu thập & làm sạch dữ liệu CSV/Excel/JSON nạp vào SQLite nhiều bảng, truy vấn JOIN/CTE/Window Function và xuất báo cáo Ngày/Tuần/Tháng (.md/.docx).",
        "workflow_type": "research",
        "use_worktree": False,
        "category": "data",
        "steps": [
            "Chạy ETL làm sạch dữ liệu đa nguồn (JSON + Excel + CSV) và cách ly dòng lỗi vào bảng `etl_rejects`",
            "Kiểm tra schema quan hệ 4 bảng (`customers`, `products`, `orders`, `order_items`) có Foreign Key",
            "Chạy truy vấn KPI bằng SQL `JOIN + CTE + Window Functions` (`LAG`, `RANK`, `Rolling 7-period`)",
            "Xuất báo cáo định kỳ Ngày/Tuần/Tháng kèm biểu đồ `.png` ra file `.md` và `.docx`",
        ],
        "prompt_template": (
            "Thực hiện quy trình ETL Đa nguồn → SQL KPI → Auto-Report định kỳ cho mục tiêu: {goal}\n"
            "Yêu cầu: tổng hợp kết quả làm sạch dữ liệu (số bản ghi nạp sạch và bản ghi bẩn trong `etl_rejects`), "
            "phân tích xu hướng tăng trưởng `LAG()`, bảng xếp hạng `RANK() OVER (PARTITION BY category)` và tỷ trọng khu vực, "
            "sau đó xuất báo cáo hoàn chỉnh dạng `.md` và `.docx` vào thư mục `reports/`."
        ),
    },
]

_UPDATABLE_FIELDS = {
    "name",
    "description",
    "workflow_type",
    "use_worktree",
    "prompt_template",
    "steps",
    "category",
}


def _normalize_steps(steps: Optional[List[Any]]) -> List[str]:
    if not steps:
        return []
    cleaned: List[str] = []
    for item in steps:
        text = str(item).strip()
        if text:
            cleaned.append(text)
    return cleaned


def _parse_steps_json(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return _normalize_steps(raw)
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return _normalize_steps(parsed)
    except (ValueError, TypeError):
        pass
    return []


def _row_to_template(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "workflow_type": row["workflow_type"],
        "use_worktree": bool(row["use_worktree"]),
        "prompt_template": row["prompt_template"],
        "steps": _parse_steps_json(row["steps_json"]),
        "category": row["category"],
        "is_builtin": bool(row["is_builtin"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def ensure_workflow_templates_schema() -> None:
    """Create the workflow_templates table if missing and seed built-in templates."""
    now = db.utc_now()
    with db.get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS workflow_templates (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                workflow_type TEXT NOT NULL DEFAULT 'general',
                use_worktree INTEGER NOT NULL DEFAULT 0,
                prompt_template TEXT NOT NULL,
                steps_json TEXT NOT NULL DEFAULT '[]',
                category TEXT NOT NULL DEFAULT 'engineering',
                is_builtin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        for tpl in _BUILTIN_TEMPLATES:
            conn.execute(
                """
                INSERT OR IGNORE INTO workflow_templates (
                    id, name, description, workflow_type, use_worktree,
                    prompt_template, steps_json, category, is_builtin,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    tpl["id"],
                    tpl["name"],
                    tpl["description"],
                    tpl["workflow_type"],
                    1 if tpl["use_worktree"] else 0,
                    tpl["prompt_template"],
                    json.dumps(tpl["steps"], ensure_ascii=False),
                    tpl["category"],
                    now,
                    now,
                ),
            )


def list_templates() -> List[Dict[str, Any]]:
    """List all workflow templates ordered with built-ins first, then newest updated."""
    ensure_workflow_templates_schema()
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM workflow_templates
            ORDER BY is_builtin DESC, updated_at DESC
            """
        ).fetchall()
    return [_row_to_template(r) for r in rows]


def get_template(tpl_id: str) -> Optional[Dict[str, Any]]:
    """Fetch a single workflow template by ID, or None if not found."""
    ensure_workflow_templates_schema()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM workflow_templates WHERE id = ?",
            (tpl_id,),
        ).fetchone()
    return _row_to_template(row) if row else None


def create_template(
    name: str,
    description: str,
    workflow_type: str,
    use_worktree: bool,
    prompt_template: str,
    steps: Optional[List[str]] = None,
    category: str = "custom",
) -> Dict[str, Any]:
    """Create a custom workflow template and return its persisted representation."""
    ensure_workflow_templates_schema()
    clean_name = (name or "").strip()
    clean_prompt = (prompt_template or "").strip()
    if not clean_name:
        raise ValueError("Tên mẫu quy trình không được để trống.")
    if not clean_prompt:
        raise ValueError("Nội dung prompt_template không được để trống.")

    tpl_id = f"tpl-{uuid.uuid4().hex[:8]}"
    now = db.utc_now()
    clean_steps = _normalize_steps(steps)
    clean_wf_type = (workflow_type or "general").strip() or "general"
    clean_category = (category or "custom").strip() or "custom"
    clean_desc = (description or "").strip()

    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO workflow_templates (
                id, name, description, workflow_type, use_worktree,
                prompt_template, steps_json, category, is_builtin,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                tpl_id,
                clean_name,
                clean_desc,
                clean_wf_type,
                1 if use_worktree else 0,
                clean_prompt,
                json.dumps(clean_steps, ensure_ascii=False),
                clean_category,
                now,
                now,
            ),
        )
    created = get_template(tpl_id)
    assert created is not None
    return created


def update_template(tpl_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Update allowed fields on an existing workflow template (is_builtin is immutable)."""
    ensure_workflow_templates_schema()
    existing = get_template(tpl_id)
    if existing is None:
        return None

    filtered = {k: v for k, v in (updates or {}).items() if k in _UPDATABLE_FIELDS}
    if not filtered:
        return existing

    assignments: List[str] = []
    params: List[Any] = []

    if "name" in filtered:
        clean_name = str(filtered["name"] or "").strip()
        if not clean_name:
            raise ValueError("Tên mẫu quy trình không được để trống.")
        assignments.append("name = ?")
        params.append(clean_name)

    if "description" in filtered:
        assignments.append("description = ?")
        params.append(str(filtered["description"] or "").strip())

    if "workflow_type" in filtered:
        clean_wf = str(filtered["workflow_type"] or "general").strip() or "general"
        assignments.append("workflow_type = ?")
        params.append(clean_wf)

    if "use_worktree" in filtered:
        assignments.append("use_worktree = ?")
        params.append(1 if bool(filtered["use_worktree"]) else 0)

    if "prompt_template" in filtered:
        clean_prompt = str(filtered["prompt_template"] or "").strip()
        if not clean_prompt:
            raise ValueError("Nội dung prompt_template không được để trống.")
        assignments.append("prompt_template = ?")
        params.append(clean_prompt)

    if "steps" in filtered:
        clean_steps = _normalize_steps(filtered["steps"])
        assignments.append("steps_json = ?")
        params.append(json.dumps(clean_steps, ensure_ascii=False))

    if "category" in filtered:
        clean_cat = str(filtered["category"] or "custom").strip() or "custom"
        assignments.append("category = ?")
        params.append(clean_cat)

    assignments.append("updated_at = ?")
    params.append(db.utc_now())
    params.append(tpl_id)

    with db.get_conn() as conn:
        conn.execute(
            f"UPDATE workflow_templates SET {', '.join(assignments)} WHERE id = ?",
            tuple(params),
        )
    return get_template(tpl_id)


def delete_template(tpl_id: str) -> bool:
    """Delete a custom workflow template; raises ValueError for built-in templates."""
    ensure_workflow_templates_schema()
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT is_builtin FROM workflow_templates WHERE id = ?",
            (tpl_id,),
        ).fetchone()
        if row is None:
            return False
        if bool(row["is_builtin"]):
            raise ValueError("Không thể xóa mẫu quy trình mặc định của hệ thống.")
        cur = conn.execute(
            "DELETE FROM workflow_templates WHERE id = ?",
            (tpl_id,),
        )
        return cur.rowcount > 0


def render_template_prompt(
    tpl: Dict[str, Any],
    user_goal: str,
    context_note: str = "",
) -> str:
    """Render a template into a structured prompt ready for orchestrator.handle_user_message."""
    goal_text = (user_goal or "").strip()
    raw_prompt = str(tpl.get("prompt_template") or "").strip()

    if "{goal}" in raw_prompt:
        rendered_body = raw_prompt.replace("{goal}", goal_text)
    elif goal_text:
        rendered_body = f"{raw_prompt}\n\nMục tiêu của người dùng: {goal_text}" if raw_prompt else goal_text
    else:
        rendered_body = raw_prompt

    sections: List[str] = []
    tpl_name = str(tpl.get("name") or "").strip()
    if tpl_name:
        sections.append(f"[Quy trình mẫu: {tpl_name}]")
    if rendered_body:
        sections.append(rendered_body)

    steps = _parse_steps_json(tpl.get("steps"))
    if steps:
        checklist = "\n".join(f"{idx}. [ ] {step}" for idx, step in enumerate(steps, start=1))
        sections.append(f"Checklist các bước thực hiện:\n{checklist}")

    note = (context_note or "").strip()
    if note:
        sections.append(f"Ghi chú ngữ cảnh bổ sung:\n{note}")

    return "\n\n".join(sections)
