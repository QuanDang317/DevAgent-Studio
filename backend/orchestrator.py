import asyncio
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from backend import database as db
from backend import worktree_manager as wt
from backend.config import get_workspace_dir
from backend.llm_gateway import MissingKeyError, QuotaExceededError, RateLimitError, invoke_agent_llm
from backend.permission_engine import get_effective_allowed_tools
from backend.project_memory import build_memory_prompt_block
from backend.test_runner import detect_test_commands
from backend.tools import ToolExecutionContext, run_shell_in_dir
from backend.ws_manager import ws_manager

_CODE_FILE_EXTENSIONS: Set[str] = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".swift",
    ".sql",
    ".sh",
}

_SHELL_TEST_CMD_RE = re.compile(
    r"(?:\bpytest\b|\bunittest\b|\bnpm\s+test\b|\bnpm\s+run\s+test\b|\bpnpm\s+test\b|\byarn\s+test\b|\bvitest\b|\bjest\b|\btsc\b|\bcargo\s+test\b|\bgo\s+test\b)",
    re.IGNORECASE,
)

_REVIEW_REWORK_RE = re.compile(
    r"\bFAIL(?:ED)?\b|KHÔNG\s+ĐẠT|CẦN\s+SỬA|CHƯA\s+ĐẠT",
    re.IGNORECASE,
)

WORKFLOW_HINTS: Dict[str, str] = {
    "general": (
        "\n### Gợi ý công cụ tài liệu & dữ liệu:\n"
        "- Khi gặp tài liệu PDF/Word/Excel, dùng `read_document`; khi tìm kiếm codebase/tài liệu, dùng `search_knowledge`.\n"
        "- Khi phân tích dữ liệu (CSV/Excel/Parquet/JSON), dùng `profile_dataset`, `query_dataset_sql`, hoặc `run_data_script` (cần duyệt). "
        "Khi xuất báo cáo Word chuyên nghiệp, dùng `export_docx_report`.\n"
    ),
    "bugfix": (
        "\n### Quy trình mẫu: SỬA BUG\n"
        "1. Dùng `search_knowledge`, `grep_search` và `read_file_lines` để định vị nhanh và xác định nguyên nhân gốc.\n"
        "2. Sửa tối thiểu, chính xác bằng `edit_file` (hoặc `write_file` nếu tạo file mới).\n"
        "3. Chạy `run_tests` để xác nhận đã hết lỗi, rồi báo rõ kết quả.\n"
    ),
    "feature": (
        "\n### Quy trình mẫu: THÊM TÍNH NĂNG\n"
        "1. Dùng `search_knowledge` / `grep_search` / `read_file_lines` đọc cấu trúc sẵn có; lập kế hoạch ngắn gọn và dùng `ask_human` nếu cần chốt phương án.\n"
        "2. Triển khai code sạch bằng `edit_file` / `write_file`, chạy `run_tests` và kiểm tra lại với Reviewer.\n"
    ),
    "review": (
        "\n### Quy trình mẫu: REVIEW CODE / TÀI LIỆU\n"
        "1. Đọc kỹ mã nguồn/tài liệu bằng `list_files`, `search_knowledge`, `grep_search`, `read_file_lines`, `read_file`, `read_document`.\n"
        "2. Nếu có dữ liệu, kiểm chứng nhanh qua `profile_dataset` / `query_dataset_sql`.\n"
        "3. Chạy `run_tests` nếu cần xác minh và chỉ ra lỗi bảo mật, lỗi logic theo mức độ ưu tiên P0/P1/P2.\n"
    ),
    "research": (
        "\n### Quy trình mẫu: NGHIÊN CỨU\n"
        "1. Tra cứu tài liệu và codebase bằng `search_knowledge`, `read_document`, `profile_dataset`, `query_dataset_sql`.\n"
        "2. Tổng hợp phân tích có cấu trúc, so sánh ưu/nhược điểm.\n"
        "3. Xuất báo cáo đầy đủ ra file Markdown (`docs/research-....md`) bằng `write_file` hoặc file Word bằng `export_docx_report`.\n"
    ),
    "campaign": (
        "\n### Quy trình mẫu: VIẾT CHIẾN DỊCH & NỘI DUNG\n"
        "1. Tham khảo tài liệu nền bằng `read_document` / `search_knowledge` (nếu có).\n"
        "2. Xây dựng mục tiêu, thông điệp chính, kịch bản/checklist triển khai.\n"
        "3. Lưu gói tài liệu hoàn chỉnh ra file `.md` (`docs/campaign-....md`) bằng `write_file` hoặc `.docx` bằng `export_docx_report` để sếp duyệt.\n"
    ),
}


def _norm(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", s.lower().strip())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def extract_mentioned_agents(
    text: str, agents: List[Dict[str, Any]], exclude_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    cleaned = re.sub(r"```[\s\S]*?```", " ", text)
    cleaned = re.sub(r"`[^`\n]*`", " ", cleaned)

    found: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    tokens = re.findall(r"@([\w\-\u00C0-\u1EF9]+)", cleaned)
    norm_tokens = [_norm(t) for t in tokens]

    for tok in norm_tokens:
        for ag in agents:
            if not ag["is_active"] or ag["id"] == exclude_id or ag["id"] in seen:
                continue
            ag_name = _norm(ag["name"])
            ag_id = _norm(ag["id"])
            if tok == ag_name or tok == ag_id:
                found.append(ag)
                seen.add(ag["id"])
                break
    return found


def _default_acceptance_criteria(role: str) -> List[str]:
    mapping = {
        "coder": [
            "Định vị mã nguồn liên quan bằng grep_search / read_file_lines trước khi sửa",
            "Áp dụng thay đổi tối thiểu, sạch sẽ bằng edit_file hoặc write_file",
            "Chạy run_tests (hoặc kiểm tra thực tế) và báo rõ kết quả",
        ],
        "reviewer": [
            "Kiểm tra diff và các file bị ảnh hưởng",
            "Rà soát lỗ hổng bảo mật, lỗi logic và edge-case theo mức P0/P1/P2",
            "Xác minh kết quả kiểm thử",
        ],
        "leader": [
            "Phân tích rõ yêu cầu, phạm vi và tiêu chí hoàn thành",
            "Điều phối đúng thành viên hoặc tạo task trên Kanban khi cần",
        ],
        "research": [
            "Phân tích có cấu trúc, nêu rõ căn cứ kỹ thuật",
            "Lưu tài liệu phân tích chi tiết ra file Markdown nếu nội dung dài",
        ],
        "content": [
            "Soạn nội dung đúng mục tiêu và ngữ cảnh dự án",
            "Lưu bộ tài liệu hoàn chỉnh ra file Markdown",
        ],
    }
    return mapping.get(role, ["Hoàn thành đúng mục tiêu được giao và báo cáo rõ kết quả."])


def _make_task_contract(
    task_id: str,
    ag: Dict[str, Any],
    objective: str,
    dependencies: Optional[List[str]] = None,
) -> Dict[str, Any]:
    role = str(ag.get("role", "custom") or "custom").lower()
    return {
        "task_id": task_id,
        "agent_id": ag["id"],
        "agent_name": ag["name"],
        "objective": objective,
        "dependencies": list(dependencies or []),
        "owned_paths": [],
        "allowed_tools": sorted(get_effective_allowed_tools(ag)),
        "acceptance_criteria": _default_acceptance_criteria(role),
        "max_tool_calls": 15 if role == "coder" else 10,
        "max_tokens": 30000,
        "status": "pending",
    }


def build_initial_task_graph(
    user_content: str,
    workflow_type: str,
    active_agents: List[Dict[str, Any]],
    mentioned: List[Dict[str, Any]],
    is_group: bool,
) -> List[Dict[str, Any]]:
    if not active_agents:
        return []

    text = (user_content or "").strip()
    if not is_group or mentioned:
        targets = mentioned[:2] if mentioned else [active_agents[0]]
        contracts: List[Dict[str, Any]] = []
        for idx, ag in enumerate(targets):
            deps = [f"T{idx}"] if idx > 0 else []
            contracts.append(
                _make_task_contract(
                    f"T{idx + 1}",
                    ag,
                    f"Xử lý trực tiếp yêu cầu được giao: {text[:180]}",
                    dependencies=deps,
                )
            )
        return contracts

    by_role: Dict[str, Dict[str, Any]] = {}
    for ag in active_agents:
        r = str(ag.get("role", "custom") or "custom").lower()
        if r not in by_role:
            by_role[r] = ag

    leader = by_role.get("leader") or active_agents[0]
    coder = by_role.get("coder")
    reviewer = by_role.get("reviewer")
    wf = (workflow_type or "general").lower()

    if wf == "bugfix":
        t1_ag = coder or leader
        contracts = [
            _make_task_contract(
                "T1",
                t1_ag,
                f"Định vị lỗi, sửa tối thiểu và chạy kiểm thử cho: {text[:160]}",
            )
        ]
        if reviewer and reviewer["id"] != t1_ag["id"]:
            contracts.append(
                _make_task_contract(
                    "T2",
                    reviewer,
                    "Kiểm tra diff thay đổi và xác minh kết quả test.",
                    dependencies=["T1"],
                )
            )
        return contracts

    if wf == "review":
        t1_ag = reviewer or leader
        return [
            _make_task_contract(
                "T1",
                t1_ag,
                f"Rà soát bảo mật, logic và chất lượng cho: {text[:180]}",
            )
        ]

    if wf == "feature":
        contracts = [
            _make_task_contract(
                "T1",
                leader,
                f"Lập kế hoạch triển khai tính năng: {text[:160]}",
            )
        ]
        prev_id = "T1"
        if coder and coder["id"] != leader["id"]:
            contracts.append(
                _make_task_contract(
                    "T2",
                    coder,
                    "Triển khai mã nguồn theo kế hoạch và chạy kiểm thử.",
                    dependencies=[prev_id],
                )
            )
            prev_id = "T2"
        if reviewer and reviewer["id"] not in {c["agent_id"] for c in contracts}:
            contracts.append(
                _make_task_contract(
                    f"T{len(contracts) + 1}",
                    reviewer,
                    "Kiểm định thay đổi, bảo mật và xác nhận test.",
                    dependencies=[prev_id],
                )
            )
        return contracts

    if wf == "general":
        is_multi_step = bool(
            re.search(
                r"\b(kế hoạch|toàn bộ|chiến dịch|phân tích|từng bước|pipeline|multi|cả team|tổng thể)\b",
                text,
                re.IGNORECASE,
            )
        )
        if len(text) < 120 and not is_multi_step:
            is_tech = bool(
                re.search(
                    r"\b(code|bug|lỗi|fix|api|test|unittest|pytest|sql|file|script|hàm|function|endpoint)\b",
                    text,
                    re.IGNORECASE,
                )
            )
            if is_tech and coder:
                return [
                    _make_task_contract(
                        "T1",
                        coder,
                        f"Xử lý nhanh yêu cầu kỹ thuật: {text}",
                    )
                ]
            return [
                _make_task_contract(
                    "T1",
                    leader,
                    f"Trả lời trực tiếp hoặc điều phối ngắn gọn: {text}",
                )
            ]

    return [
        _make_task_contract(
            "T1",
            leader,
            f"Phân tích yêu cầu và điều phối thành viên phù hợp: {text[:180]}",
        )
    ]


def build_system_instruction(
    agent: Dict[str, Any],
    all_agents: List[Dict[str, Any]],
    is_group: bool,
    user_name: str,
    workflow_type: str = "general",
    branch_name: str = "",
    memory_block: str = "",
    task_contract: Optional[Dict[str, Any]] = None,
    fix_context: Optional[Dict[str, Any]] = None,
) -> str:
    roster = "\n".join(
        f"- @{a['name']} (id: {a['id']}) — {a['role_title']}"
        for a in all_agents
        if a["is_active"]
    )
    wt_note = (
        f"- Run này đang chạy trên **nhánh Git cô lập `{branch_name}`** (Git Worktree riêng). Mọi sửa đổi sẽ chờ sếp review diff rồi mới merge vào nhánh chính.\n"
        if branch_name
        else ""
    )
    collab_rules = (
        f"\n\n### Đội ngũ hiện tại:\n{roster}\n\n"
        f"### Quy tắc phối hợp trong {'Phòng họp chung' if is_group else 'Chat riêng 1-1'}:\n"
        f"- Người dùng là **{user_name}**. Xưng hô tự nhiên, rõ ràng bằng tiếng Việt.\n"
        f"{wt_note}"
        "- **NGUYÊN TẮC THỰC THI (QUAN TRỌNG):** Khi yêu cầu cần tạo/sửa file, đọc tài liệu, soi dataset, chạy SQL, vẽ biểu đồ, chạy test hay tạo ảnh, PHẢI gọi thẳng function tool ngay lập tức. TUYỆT ĐỐI KHÔNG chỉ nhắn 'nhận lệnh ngay / mình sẽ làm / bắt tay vào làm ngay đây' mà chưa gọi tool.\n"
        "- Khi tạo tài liệu hoặc mã nguồn mới, dùng `write_file`; khi sửa một phần file có sẵn, ưu tiên `grep_search`, `read_file_lines` và `edit_file`.\n"
        "- Nếu cần người dùng ra quyết định giữa các phương án, dùng `ask_human(question, options=[...])` để tạm dừng và hiện nút chọn nhanh.\n"
        "- Nếu cần tạo đầu việc trên Kanban, dùng `create_task`.\n"
    )
    if is_group:
        collab_rules += (
            "- Để bàn giao bước tiếp theo cho một đồng đội, nhắc `@Tên` ở cuối tin nhắn.\n"
            "- KHÔNG tự nhắc tên chính mình.\n"
        )
    else:
        collab_rules += (
            "- Đây là chat riêng 1-1. Có thể dùng `ask_teammate` để hỏi đồng đội khác khi cần.\n"
        )
    wf_hint = WORKFLOW_HINTS.get(workflow_type, "")

    contract_block = ""
    if task_contract:
        criteria_lines = "\n".join(f"  - {c}" for c in (task_contract.get("acceptance_criteria") or []))
        owned = ", ".join(task_contract.get("owned_paths") or []) or "Toàn bộ Workspace hợp lệ"
        contract_block = (
            "\n\n<task_contract>\n"
            f"- task_id: {task_contract.get('task_id', '')}\n"
            f"- objective: {task_contract.get('objective', '')}\n"
            f"- owned_paths: {owned}\n"
            f"- max_tool_calls: {task_contract.get('max_tool_calls', 10)}\n"
            f"- acceptance_criteria:\n{criteria_lines}\n"
            "</task_contract>"
        )

    fix_block = ""
    if fix_context:
        attempt = fix_context.get("attempt", 1)
        max_r = fix_context.get("max_retries", 2)
        lines = [f"\n\n=== NGỮ CẢNH SỬA LẠI (Lần {attempt}/{max_r}) ==="]
        failed_test = fix_context.get("failed_test")
        if isinstance(failed_test, dict) and failed_test:
            lines.append(
                f"- Lệnh test lỗi: `{failed_test.get('command', '')}` (exit_code={failed_test.get('exit_code', 1)})"
            )
            excerpt = str(failed_test.get("output_excerpt") or "").strip()
            if excerpt:
                lines.append(f"- Chi tiết lỗi:\n```\n{excerpt[:500]}\n```")
        feedback = str(fix_context.get("feedback_excerpt") or "").strip()
        if feedback:
            rev_name = fix_context.get("reviewer_name") or "Reviewer"
            lines.append(f"- Góp ý từ {rev_name}: {feedback[:600]}")
        changed = fix_context.get("files_changed") or []
        if changed:
            lines.append(
                f"- Các file đang có thay đổi (PHẢI giữ nguyên các phần diff hợp lệ hiện tại): {', '.join(changed[:15])}"
            )
        lines.append(
            "- Yêu cầu: Giữ nguyên diff hợp lệ hiện có, CHỈ sửa đúng phần lỗi test hoặc góp ý nêu trên, rồi chạy lại test để xác minh."
        )
        fix_block = "\n".join(lines)

    mem_section = f"\n\n{memory_block}" if memory_block else ""
    return agent["system_prompt"] + collab_rules + wf_hint + contract_block + fix_block + mem_section


class _EvidenceTrackingToolContext(ToolExecutionContext):
    """Subclass of ToolExecutionContext that captures tool execution results for Evidence Gate."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.tool_executions: List[Dict[str, Any]] = []

    async def execute(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        res = await super().execute(name, arguments)
        self.tool_executions.append(
            {
                "tool": name,
                "args": dict(arguments or {}),
                "result": res if isinstance(res, dict) else {"raw": res},
            }
        )
        return res


def _append_unique(items: List[str], value: Optional[str]) -> None:
    cleaned = str(value or "").strip()
    if cleaned and cleaned not in items:
        items.append(cleaned)


def _has_code_files(paths: List[str]) -> bool:
    for p in paths:
        ext = Path(str(p).strip()).suffix.lower()
        if ext in _CODE_FILE_EXTENSIONS:
            return True
    return False


def _collect_turn_evidence(
    tool_ctx: ToolExecutionContext,
    res: Any,
    job_id: Optional[str] = None,
) -> Dict[str, Any]:
    files_changed: List[str] = []
    tests_run: List[Dict[str, Any]] = []
    sources_cited: List[str] = []
    warnings: List[str] = []
    latest_raw_test: Optional[Dict[str, Any]] = None

    tracked = list(getattr(tool_ctx, "tool_executions", None) or [])
    res_calls = list(getattr(res, "tool_calls", None) or [])
    log_calls = list(getattr(tool_ctx, "tool_call_logs", None) or [])

    if tracked:
        executions = tracked
        if len(res_calls) > len(tracked):
            executions = executions + res_calls[len(tracked):]
    elif res_calls:
        executions = res_calls
    else:
        executions = log_calls

    for item in executions:
        if not isinstance(item, dict):
            continue
        tname = str(item.get("tool") or "").strip()
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        result = item.get("result") if isinstance(item.get("result"), dict) else {}

        if tname in ("write_file", "edit_file", "delete_file"):
            if result.get("ok") is not False:
                path = (result.get("artifact") or {}).get("path") or result.get("path") or args.get("path")
                _append_unique(files_changed, str(path) if path else None)

        elif tname == "run_tests":
            if not result and job_id:
                job_row = db.get_job(job_id) or {}
                ts = job_row.get("test_summary")
                if isinstance(ts, dict):
                    result = ts
            if result.get("detected") is False:
                _append_unique(warnings, "Không phát hiện bộ test tự động trong workspace.")
            elif result:
                ok_flag = bool(result.get("ok"))
                exit_code = int(result["exit_code"]) if result.get("exit_code") is not None else (0 if ok_flag else 1)
                cmd_label = str(
                    result.get("display_cmd")
                    or result.get("label")
                    or result.get("command_id")
                    or args.get("command_id")
                    or "run_tests"
                )
                passed = int(result.get("passed", 0) or 0)
                failed = int(result.get("failed", 0 if ok_flag else 1) or 0)
                summary = str(result.get("summary") or result.get("error") or ("Test đạt" if ok_flag else "Test thất bại"))
                output_excerpt = str(result.get("output") or result.get("error") or "")[:400]
                tests_run.append(
                    {
                        "command": cmd_label,
                        "exit_code": exit_code,
                        "ok": ok_flag and exit_code == 0,
                        "passed": passed,
                        "failed": failed,
                        "summary": summary,
                        "output_excerpt": output_excerpt,
                    }
                )
                latest_raw_test = dict(result)

        elif tname in ("run_shell_command", "run_shell"):
            cmd = str(args.get("command") or "").strip()
            if cmd and _SHELL_TEST_CMD_RE.search(cmd) and result.get("status") not in ("waiting_approval", "denied"):
                exit_code = int(result["exit_code"]) if result.get("exit_code") is not None else (0 if result.get("ok", True) else 1)
                ok_flag = bool(result.get("ok", exit_code == 0)) and exit_code == 0
                raw_out = "\n".join(
                    p
                    for p in (
                        str(result.get("stdout") or "").strip(),
                        str(result.get("stderr") or "").strip(),
                        str(result.get("error") or "").strip(),
                    )
                    if p
                )
                rec = {
                    "command": cmd,
                    "exit_code": exit_code,
                    "ok": ok_flag,
                    "passed": 1 if ok_flag else 0,
                    "failed": 0 if ok_flag else 1,
                    "summary": f"Shell test {'đạt' if ok_flag else 'thất bại'} (exit_code={exit_code})",
                    "output_excerpt": raw_out[:400],
                }
                tests_run.append(rec)
                latest_raw_test = dict(rec)

        if tname in (
            "read_file",
            "read_file_lines",
            "read_document",
            "rag_search",
            "search_knowledge",
            "grep_search",
            "profile_dataset",
            "query_dataset_sql",
        ):
            if result.get("ok") is not False:
                if tname in ("read_file", "read_file_lines", "read_document", "profile_dataset"):
                    _append_unique(sources_cited, str(result.get("path") or args.get("path") or ""))
                elif tname in ("rag_search", "search_knowledge"):
                    for hit in result.get("hits") or []:
                        if isinstance(hit, dict) and hit.get("rel_path"):
                            _append_unique(sources_cited, str(hit["rel_path"]))
                    q = str(args.get("query") or "").strip()
                    if q:
                        _append_unique(sources_cited, f"rag:{q[:80]}")
                elif tname == "grep_search":
                    for m in (result.get("matches") or [])[:5]:
                        if isinstance(m, dict) and m.get("path"):
                            _append_unique(sources_cited, str(m["path"]))
                    pat = str(args.get("pattern") or "").strip()
                    if pat:
                        _append_unique(sources_cited, f"grep:{pat[:80]}")
                elif tname == "query_dataset_sql":
                    dp = str(args.get("dataset_path") or "").strip()
                    sq = str(args.get("sql_query") or "").strip()
                    _append_unique(sources_cited, dp or (f"sql:{sq[:80]}" if sq else ""))

    for art in list(getattr(tool_ctx, "created_artifacts", None) or []) + list(getattr(res, "artifacts", None) or []):
        if isinstance(art, dict) and art.get("path"):
            _append_unique(files_changed, str(art["path"]))

    return {
        "files_changed": files_changed,
        "tests_run": tests_run,
        "sources_cited": sources_cited,
        "warnings": warnings,
        "latest_raw_test": latest_raw_test,
    }


def _merge_evidence(acc: Dict[str, Any], turn_ev: Dict[str, Any]) -> None:
    for p in turn_ev.get("files_changed") or []:
        _append_unique(acc["files_changed"], p)
    for t in turn_ev.get("tests_run") or []:
        acc["tests_run"].append(t)
    for s in turn_ev.get("sources_cited") or []:
        _append_unique(acc["sources_cited"], s)
    for w in turn_ev.get("warnings") or []:
        _append_unique(acc["warnings"], w)
    if turn_ev.get("latest_raw_test"):
        acc["latest_raw_test"] = turn_ev["latest_raw_test"]


def _evaluate_evidence_gate(
    existing: Dict[str, Any],
    final_status: str,
    final_stage: str,
    evidence_state: Dict[str, Any],
    active_agents: List[Dict[str, Any]],
    turns_done: int,
    fix_attempts: int,
    max_fix_retries: int,
    is_demo_mode: bool,
    diff_info: Dict[str, Any],
    detected_cmds: List[Dict[str, Any]],
) -> tuple[str, str, Dict[str, Any]]:
    workflow_type = str(existing.get("workflow_type") or "general").lower()
    files_changed: List[str] = list(evidence_state.get("files_changed") or [])
    for f in diff_info.get("files") or []:
        if isinstance(f, dict) and f.get("path"):
            _append_unique(files_changed, str(f["path"]))

    has_worktree_changes = bool(diff_info.get("has_changes"))
    tests_run: List[Dict[str, Any]] = list(evidence_state.get("tests_run") or [])
    latest_test = tests_run[-1] if tests_run else None
    sources_cited: List[str] = list(evidence_state.get("sources_cited") or [])
    pending_agents: List[str] = list(evidence_state.get("pending_agents") or [])
    missing_requirements: List[str] = list(evidence_state.get("missing_requirements") or [])
    warnings: List[str] = list(evidence_state.get("warnings") or [])
    last_verified_step = str(evidence_state.get("last_verified_step") or "")
    next_step = str(evidence_state.get("next_step") or "")
    next_agent_id: Optional[str] = evidence_state.get("next_agent_id")

    coder_id = next(
        (
            a["id"]
            for a in active_agents
            if str(a.get("role", "")).lower() == "coder" or str(a.get("id", "")).lower() == "coder"
        ),
        existing.get("current_agent_id"),
    )
    research_id = next(
        (
            a["id"]
            for a in active_agents
            if str(a.get("role", "")).lower() == "research" or str(a.get("id", "")).lower() == "research"
        ),
        existing.get("current_agent_id"),
    )

    verified = False
    if not last_verified_step:
        if latest_test is not None and latest_test.get("ok") and int(latest_test.get("exit_code", 0)) == 0:
            last_verified_step = f"Kiểm thử đạt: {latest_test.get('summary') or latest_test.get('command', 'tests')}"
        elif sources_cited:
            last_verified_step = f"Đã tham chiếu {len(sources_cited)} nguồn"
        elif files_changed:
            last_verified_step = f"Đã cập nhật {len(files_changed)} file"
        elif turns_done > 0:
            last_verified_step = f"Đã hoàn tất {turns_done} lượt xử lý"

    if latest_test is not None and (not latest_test.get("ok") or int(latest_test.get("exit_code", 0)) != 0):
        verified = False
        final_status = "needs_attention"
        final_stage = "needs_attention"
        _append_unique(
            missing_requirements,
            f"Kiểm thử thất bại: {latest_test.get('command', 'test')} (exit_code={latest_test.get('exit_code', 1)})",
        )
        next_step = "Sửa lỗi kiểm thử và chạy lại test"
        next_agent_id = coder_id

    elif final_status == "incomplete" or pending_agents:
        verified = False
        final_status = "incomplete"
        final_stage = "needs_attention"
        if pending_agents and not any("còn thành viên chưa chạy" in m for m in missing_requirements):
            _append_unique(
                missing_requirements,
                f"Hết lượt phối hợp; còn thành viên chưa chạy: {', '.join(pending_agents)}",
            )
        if not next_step:
            next_step = (
                f"Tiếp tục lượt cho {', '.join(pending_agents)}"
                if pending_agents
                else "Tiếp tục hoàn thiện tác vụ"
            )

    elif workflow_type == "research":
        if not sources_cited and not is_demo_mode:
            verified = False
            final_status = "needs_attention"
            final_stage = "needs_attention"
            _append_unique(
                missing_requirements,
                "Tác vụ nghiên cứu chưa có bằng chứng đọc tệp hoặc truy vấn RAG",
            )
            next_step = "Đọc tài liệu nguồn hoặc tra cứu RAG để có căn cứ xác thực"
            next_agent_id = research_id
        else:
            verified = True
            if sources_cited:
                last_verified_step = f"Đã đối chiếu {len(sources_cited)} nguồn tài liệu/RAG"
            if has_worktree_changes:
                final_status = "ready_to_merge"
                final_stage = "verifying"
                next_step = "Xem diff trong Run Center và bấm Duyệt & Merge"
            else:
                final_status = "completed"
                final_stage = "completed"

    elif final_status == "needs_attention":
        verified = False
        final_stage = "needs_attention"
        if not missing_requirements:
            _append_unique(missing_requirements, "Cần kiểm tra và sửa lại theo yêu cầu trước khi hoàn tất")

    elif (files_changed or has_worktree_changes) and not tests_run:
        is_coding_wf = workflow_type in ("bugfix", "feature", "general")
        has_code_change = (
            _has_code_files(files_changed)
            or (workflow_type in ("bugfix", "feature") and has_worktree_changes)
            or (not files_changed and has_worktree_changes)
        )
        if detected_cmds and is_coding_wf and has_code_change and not is_demo_mode:
            verified = False
            final_status = "needs_attention"
            final_stage = "needs_attention"
            _append_unique(missing_requirements, "Đã sửa mã nguồn nhưng chưa chạy kiểm thử tự động")
            next_step = "Chạy bộ kiểm thử tự động để xác minh thay đổi"
            next_agent_id = coder_id
        elif not detected_cmds:
            _append_unique(warnings, "Không phát hiện bộ test tự động trong workspace.")
            verified = True
            last_verified_step = f"Đã cập nhật {len(files_changed)} file (không có bộ test tự động)"
            if has_worktree_changes:
                final_status = "ready_to_merge"
                final_stage = "verifying"
                next_step = "Xem diff trong Run Center và bấm Duyệt & Merge"
            else:
                final_status = "completed"
                final_stage = "completed"
        else:
            verified = True
            last_verified_step = f"Đã cập nhật {len(files_changed)} file"
            if has_worktree_changes:
                final_status = "ready_to_merge"
                final_stage = "verifying"
                next_step = "Xem diff trong Run Center và bấm Duyệt & Merge"
            else:
                final_status = "completed"
                final_stage = "completed"

    elif has_worktree_changes and latest_test is not None and latest_test.get("ok"):
        verified = True
        final_status = "ready_to_merge"
        final_stage = "verifying"
        last_verified_step = f"Kiểm thử đạt: {latest_test.get('summary') or latest_test.get('command', 'tests')}"
        next_step = "Xem diff trong Run Center và bấm Duyệt & Merge"

    else:
        verified = True
        if latest_test is not None and latest_test.get("ok"):
            last_verified_step = f"Kiểm thử đạt: {latest_test.get('summary') or latest_test.get('command', 'tests')}"
        elif sources_cited:
            last_verified_step = f"Đã tham chiếu {len(sources_cited)} nguồn"
        elif turns_done > 0:
            last_verified_step = f"Đã hoàn tất {turns_done} lượt xử lý"
        final_status = "completed"
        final_stage = "completed"

    evidence = {
        "verified": bool(verified),
        "workflow_type": workflow_type,
        "files_changed": files_changed,
        "tests_run": tests_run,
        "sources_cited": sources_cited,
        "pending_agents": pending_agents,
        "missing_requirements": missing_requirements,
        "warnings": warnings,
        "last_verified_step": last_verified_step,
        "next_step": next_step,
        "next_agent_id": next_agent_id,
        "fix_attempts": int(fix_attempts),
        "max_fix_retries": int(max_fix_retries),
    }
    return final_status, final_stage, evidence


def _sanitize_user_attachments(
    attachments: Optional[List[Dict[str, Any]]],
    workspace_override: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    if not attachments:
        return []
    from backend.tools import _effective_workspace, _infer_file_type, _resolve_safe_path

    ws = _effective_workspace(workspace_override)
    valid: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for item in attachments[:10]:
        if not isinstance(item, dict):
            continue
        raw_path = str(item.get("path", "")).strip()
        if not raw_path:
            continue
        try:
            target = _resolve_safe_path(raw_path, workspace_override=ws)
        except ValueError:
            continue
        if not target.exists() or not target.is_file():
            continue
        rel = target.relative_to(ws).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        try:
            stat = target.stat()
            size_bytes = int(item.get("size_bytes") or stat.st_size)
            updated_at = float(item.get("updated_at") or stat.st_mtime)
        except OSError:
            continue
        valid.append(
            {
                "filename": str(item.get("filename") or target.name),
                "path": rel,
                "size_bytes": size_bytes,
                "file_type": str(item.get("file_type") or _infer_file_type(target.name)),
                "summary": str(item.get("summary") or ""),
                "updated_at": updated_at,
            }
        )
    return valid


class TeamOrchestrator:
    def __init__(self) -> None:
        self._running_tasks: Dict[str, asyncio.Task] = {}
        self._cancel_flags: Dict[str, bool] = {}
        self._active_jobs: Dict[str, str] = {}
        self._approve_locks: Dict[str, asyncio.Lock] = {}
        self._channel_locks: Dict[str, asyncio.Lock] = {}

    def _get_approve_lock(self, job_id: str) -> asyncio.Lock:
        lock = self._approve_locks.get(job_id)
        if lock is None:
            lock = asyncio.Lock()
            self._approve_locks[job_id] = lock
        return lock

    def _get_channel_lock(self, channel_id: str) -> asyncio.Lock:
        lock = self._channel_locks.get(channel_id)
        if lock is None:
            lock = asyncio.Lock()
            self._channel_locks[channel_id] = lock
        return lock

    def _resolve_job_workspace(self, job: Dict[str, Any]) -> Path:
        """Resolve the pinned execution workspace for a Run; never fall back to live UI workspace if worktree vanished."""
        wt_path_str = (job.get("worktree_path") or "").strip()
        if wt_path_str:
            wt_path = Path(wt_path_str)
            if not wt_path.exists():
                raise RuntimeError(
                    f"Worktree cô lập của Run không còn tồn tại ({wt_path_str}). Đã dừng an toàn để tránh chạy nhầm trên Workspace chính."
                )
            return wt_path
        pinned = (job.get("workspace_path") or "").strip()
        if pinned:
            return Path(pinned)
        return get_workspace_dir()

    def is_running(self, channel_id: str) -> bool:
        t = self._running_tasks.get(channel_id)
        return bool(t and not t.done())

    async def _broadcast_run(self, job_id: str) -> Optional[Dict[str, Any]]:
        run_data = db.get_run_with_steps(job_id)
        if run_data:
            await ws_manager.broadcast("job_updated", run_data)
        return run_data

    async def stop_channel(self, channel_id: str) -> None:
        self._cancel_flags[channel_id] = True
        t = self._running_tasks.get(channel_id)
        if t and not t.done():
            t.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(t), timeout=2.5)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        job_id = self._active_jobs.pop(channel_id, None)
        if job_id:
            db.update_job(job_id, status="cancelled", stage="cancelled", error_message="Đã dừng theo yêu cầu.")
            db.add_job_step(job_id, "info", "Run đã được dừng bởi người dùng", status="rejected")
            await self._broadcast_run(job_id)
        await ws_manager.broadcast("typing", {"channel_id": channel_id, "agent": None, "status_text": ""})

    async def stop_run(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = db.get_job(job_id)
        if not job:
            return None
        if self._active_jobs.get(job["channel_id"]) == job_id:
            await self.stop_channel(job["channel_id"])
        else:
            db.update_job(job_id, status="cancelled", stage="cancelled", error_message="Đã hủy.")
            db.add_job_step(job_id, "info", "Run đã bị hủy", status="rejected")
            await self._broadcast_run(job_id)

        latest = db.get_job(job_id) or job
        wt_path = latest.get("worktree_path") or ""
        branch_name = latest.get("branch_name") or ""
        if wt_path and not latest.get("merged"):
            diff = await asyncio.to_thread(wt.get_worktree_diff, wt_path, branch_name)
            if not diff.get("has_changes"):
                run_ws = Path(latest["workspace_path"]) if latest.get("workspace_path") else get_workspace_dir()
                await asyncio.to_thread(wt.discard_run_worktree, run_ws, wt_path, branch_name)
                db.update_job(job_id, worktree_path="", branch_name="")
                await self._broadcast_run(job_id)
        return db.get_run_with_steps(job_id)

    async def stop_all(self) -> None:
        channel_ids = list(self._running_tasks.keys())
        for cid in channel_ids:
            self._cancel_flags[cid] = True
        await asyncio.gather(*(self.stop_channel(cid) for cid in channel_ids), return_exceptions=True)

    async def handle_user_message(
        self,
        channel_id: str,
        content: str,
        user_name: Optional[str] = None,
        workflow_type: str = "general",
        use_worktree: bool = False,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        channel = db.get_channel(channel_id)
        if not channel:
            raise ValueError("Không tìm thấy kênh chat.")

        settings = db.get_all_settings()
        display_user = user_name or settings.get("user_name", "Sếp")
        valid_attachments = _sanitize_user_attachments(attachments)

        # If this channel has a Run waiting for human answer, route the reply straight into approving/resuming it!
        waiting_job = db.get_waiting_job_for_channel(channel_id)
        if waiting_job:
            user_msg = db.add_message(
                channel_id=channel_id,
                sender_type="user",
                sender_id="user",
                sender_name=display_user,
                content=content,
                sender_emoji="👤",
                sender_color="#1e293b",
                artifacts=valid_attachments,
            )
            await ws_manager.broadcast("message", user_msg)
            await self.approve_run(waiting_job["id"], decision="approve", answer=content, post_user_msg=False)
            return user_msg

        user_msg = db.add_message(
            channel_id=channel_id,
            sender_type="user",
            sender_id="user",
            sender_name=display_user,
            content=content,
            sender_emoji="👤",
            sender_color="#1e293b",
            artifacts=valid_attachments,
        )
        await ws_manager.broadcast("message", user_msg)

        async with self._get_channel_lock(channel_id):
            if self.is_running(channel_id):
                await self.stop_channel(channel_id)
            self._cancel_flags[channel_id] = False

            ws = get_workspace_dir()
            job = db.create_job(
                channel_id=channel_id,
                title=content.strip()[:120],
                workflow_type=workflow_type or "general",
                workspace_path=str(ws),
            )

            # Create isolated Git Worktree if requested, otherwise save non-destructive Git Snapshot
            if use_worktree:
                if wt.is_git_repo(ws):
                    try:
                        wt_info = await asyncio.to_thread(wt.create_run_worktree, ws, job["id"])
                        job = db.update_job(
                            job["id"],
                            worktree_path=wt_info["worktree_path"],
                            branch_name=wt_info["branch_name"],
                        ) or job
                        db.add_job_step(
                            job["id"],
                            "worktree",
                            f"Tạo Git Worktree cô lập ({wt_info['branch_name']})",
                            f"Nhánh gốc: {wt_info['base_branch']} • Đường dẫn: {wt_info['worktree_path']}",
                        )
                    except Exception as exc:
                        reason_txt = str(exc)[:250]
                        db.add_job_step(
                            job["id"],
                            "worktree",
                            "Không thể tạo Git Worktree cô lập — tạm dừng chờ người dùng quyết định",
                            reason_txt,
                            status="error",
                        )
                        db.update_job(
                            job["id"],
                            status="waiting_human",
                            stage="waiting_approval",
                            question="Không thể tạo Git Worktree cô lập. Bạn có muốn chạy trực tiếp trên Workspace chính không?",
                            options=["Chạy trực tiếp trên Workspace chính", "Dừng Run"],
                            pending_action={
                                "type": "worktree_fallback",
                                "reason": reason_txt,
                                "workspace_path": str(ws),
                                "user_content": content,
                            },
                        )
                        await self._broadcast_run(job["id"])
                        return user_msg
                else:
                    db.add_job_step(
                        job["id"],
                        "worktree",
                        "Workspace chưa khởi tạo Git — chạy trực tiếp trên thư mục hiện tại",
                        "Bấm 'Khởi tạo Git' trong Run Center để bật Worktree & Diff Review.",
                    )
            elif wt.is_git_repo(ws):
                try:
                    snap = await asyncio.to_thread(wt.create_git_snapshot, ws, job["id"])
                    if snap.get("ok"):
                        job = db.update_job(job["id"], snapshot_ref=snap["snapshot_ref"]) or job
                        db.add_job_step(job["id"], "worktree", snap["message"], snap["snapshot_ref"])
                except Exception as exc:
                    db.add_job_step(
                        job["id"],
                        "worktree",
                        "Không thể tạo Git Snapshot",
                        str(exc)[:250],
                        status="error",
                    )

            all_agents = db.list_agents()
            active_agents = [a for a in all_agents if a["is_active"]]
            is_group = channel["type"] == "group"
            if not is_group:
                dm_ag = (
                    db.get_agent(channel["agent_id"])
                    if channel.get("agent_id")
                    else (active_agents[0] if active_agents else None)
                )
                mentioned = [dm_ag] if dm_ag else []
            else:
                mentioned = extract_mentioned_agents(content, active_agents)

            task_graph = build_initial_task_graph(
                user_content=content,
                workflow_type=workflow_type or "general",
                active_agents=active_agents,
                mentioned=mentioned,
                is_group=is_group,
            )
            if task_graph:
                job = db.update_job(job["id"], task_graph=task_graph) or job

            db.add_job_step(job["id"], "plan", "Tiếp nhận yêu cầu & bắt đầu lập kế hoạch", content[:400])
            self._active_jobs[channel_id] = job["id"]
            await self._broadcast_run(job["id"])

            task = asyncio.create_task(
                self._run_conversation_turn(
                    channel=channel,
                    user_content=content,
                    user_name=display_user,
                    job_id=job["id"],
                    resume_agent_id=None,
                    approved_commands=set(),
                    approved_actions=set(),
                )
            )
            self._running_tasks[channel_id] = task
        return user_msg

    async def approve_run(
        self,
        job_id: str,
        decision: str,
        answer: Optional[str] = None,
        post_user_msg: bool = True,
    ) -> Dict[str, Any]:
        """Handle user approval/rejection of a waiting Run (either ask_human choice or pending risky shell command)."""
        async with self._get_approve_lock(job_id):
            job = db.get_job(job_id)
            if not job:
                raise ValueError("Không tìm thấy Run.")
            if job.get("status") != "waiting_human" or not job.get("pending_action"):
                raise RuntimeError("Run này không ở trạng thái chờ duyệt hoặc đã được xử lý trước đó.")

            channel = db.get_channel(job["channel_id"])
            if not channel:
                raise ValueError("Không tìm thấy kênh của Run.")

            settings = db.get_all_settings()
            display_user = settings.get("user_name", "Sếp")
            pending = job.get("pending_action") or {}
            approved_commands: Set[str] = set()
            approved_actions: Set[str] = set()
            resume_text = ""

            # Validate pinned workspace/worktree BEFORE mutating job away from waiting_human
            ws_target = self._resolve_job_workspace(job)

            # Atomically transition away from waiting_human BEFORE any await / shell execution
            db.update_job(
                job_id,
                status="running",
                stage="executing",
                answer=answer or decision,
                pending_action={},
                options=[],
            )
            await self._broadcast_run(job_id)

            if pending.get("type") == "worktree_fallback":
                ans_norm = _norm(answer or "")
                user_cancelled = decision != "approve" or bool(
                    re.search(r"\b(?:dung|huy|stop|cancel|reject|tu\s+choi)\b", ans_norm)
                )
                if user_cancelled:
                    db.update_job(
                        job_id,
                        status="cancelled",
                        stage="cancelled",
                        error_message="Đã dừng Run theo lựa chọn của người dùng khi không tạo được Worktree cô lập.",
                    )
                    db.add_job_step(job_id, "approval_decision", "Đã từ chối chạy trực tiếp trên Workspace chính", status="rejected")
                    await self._broadcast_run(job_id)
                    return db.get_run_with_steps(job_id) or job

                db.add_job_step(job_id, "approval_decision", "Người dùng đồng ý chạy trực tiếp trên Workspace đã ghim", status="ok")
                resume_text = str(pending.get("user_content") or job.get("title") or "Tiếp tục yêu cầu.")
                if wt.is_git_repo(ws_target) and not job.get("snapshot_ref"):
                    try:
                        snap = await asyncio.to_thread(wt.create_git_snapshot, ws_target, job_id)
                        if snap.get("ok"):
                            job = db.update_job(job_id, snapshot_ref=snap["snapshot_ref"]) or job
                            db.add_job_step(job_id, "worktree", snap["message"], snap["snapshot_ref"])
                    except Exception:
                        pass
                if not (job.get("task_graph") or []):
                    all_agents = db.list_agents()
                    active_agents = [a for a in all_agents if a["is_active"]]
                    is_group = channel["type"] == "group"
                    mentioned = (
                        extract_mentioned_agents(resume_text, active_agents)
                        if is_group
                        else [
                            ag
                            for ag in [
                                db.get_agent(channel["agent_id"]) if channel.get("agent_id") else (active_agents[0] if active_agents else None)
                            ]
                            if ag
                        ]
                    )
                    tg = build_initial_task_graph(
                        user_content=resume_text,
                        workflow_type=job.get("workflow_type") or "general",
                        active_agents=active_agents,
                        mentioned=mentioned,
                        is_group=is_group,
                    )
                    if tg:
                        job = db.update_job(job_id, task_graph=tg) or job
            elif pending.get("type") == "shell":
                cmd = str(pending.get("command", ""))
                approval_key = str(pending.get("approval_key", ""))
                if decision == "approve":
                    approved_commands.add(cmd)
                    approved_actions.add(cmd)
                    if approval_key:
                        approved_actions.add(approval_key)
                    db.add_job_step(job_id, "approval_decision", f"Đã duyệt chạy lệnh: {cmd[:60]}", status="ok")
                    cmd_result = await run_shell_in_dir(cmd, ws_target)
                    out_preview = (cmd_result.get("stdout") or cmd_result.get("stderr") or cmd_result.get("error") or "(không có output)")[:1200]
                    db.add_job_step(
                        job_id,
                        "tool",
                        f"Kết quả lệnh đã duyệt (exit {cmd_result.get('exit_code', '?')})",
                        out_preview,
                        status="ok" if cmd_result.get("ok") else "error",
                    )
                    sys_msg = db.add_message(
                        channel_id=job["channel_id"],
                        sender_type="system",
                        sender_id="system",
                        sender_name="Đã duyệt lệnh",
                        content=f"Đã chạy lệnh được duyệt `{cmd}` (exit `{cmd_result.get('exit_code', '?')}`):\n```\n{out_preview[:800]}\n```",
                        sender_emoji="✅",
                        sender_color="#10b981",
                    )
                    await ws_manager.broadcast("message", sys_msg)
                    resume_text = f"Người dùng đã duyệt và chạy lệnh `{cmd}` xong. Hãy tiếp tục công việc dựa trên kết quả vừa rồi."
                else:
                    db.add_job_step(job_id, "approval_decision", f"Đã từ chối lệnh: {cmd[:60]}", answer or "", status="rejected")
                    sys_msg = db.add_message(
                        channel_id=job["channel_id"],
                        sender_type="system",
                        sender_id="system",
                        sender_name="Từ chối lệnh",
                        content=f"Người dùng đã **từ chối** chạy lệnh `{cmd}`." + (f" Lý do: {answer}" if answer else ""),
                        sender_emoji="⛔",
                        sender_color="#ef4444",
                    )
                    await ws_manager.broadcast("message", sys_msg)
                    resume_text = f"Người dùng đã từ chối chạy lệnh `{cmd}`. Hãy chọn giải pháp khác không cần lệnh đó."
            elif pending.get("type") == "tool_approval":
                tool_name = str(pending.get("tool_name", ""))
                approval_key = str(pending.get("approval_key", ""))
                if decision == "approve":
                    if approval_key:
                        approved_actions.add(approval_key)
                    db.add_job_step(
                        job_id,
                        "approval_decision",
                        f"Đã duyệt thao tác {tool_name}",
                        approval_key or str(pending.get("reason", "")),
                        status="ok",
                    )
                    sys_msg = db.add_message(
                        channel_id=job["channel_id"],
                        sender_type="system",
                        sender_id="system",
                        sender_name="Đã duyệt thao tác",
                        content=f"Người dùng đã **duyệt** thao tác `{tool_name}` (`{approval_key}`). Đang tiếp tục...",
                        sender_emoji="✅",
                        sender_color="#10b981",
                    )
                    await ws_manager.broadcast("message", sys_msg)
                    resume_text = (
                        f"Người dùng đã duyệt thao tác `{tool_name}` (`{approval_key}`). "
                        f"Hãy gọi lại tool `{tool_name}` với tham số phù hợp để hoàn tất công việc."
                    )
                else:
                    db.add_job_step(
                        job_id,
                        "approval_decision",
                        f"Đã từ chối thao tác {tool_name}",
                        answer or str(pending.get("reason", "")),
                        status="rejected",
                    )
                    sys_msg = db.add_message(
                        channel_id=job["channel_id"],
                        sender_type="system",
                        sender_id="system",
                        sender_name="Từ chối thao tác",
                        content=f"Người dùng đã **từ chối** thao tác `{tool_name}`." + (f" Lý do: {answer}" if answer else ""),
                        sender_emoji="⛔",
                        sender_color="#ef4444",
                    )
                    await ws_manager.broadcast("message", sys_msg)
                    resume_text = f"Người dùng đã từ chối thao tác `{tool_name}`. Hãy chọn phương án khác không dùng thao tác đó."
            else:
                # Question / option choice approval
                chosen = (answer or "").strip() or ("Đồng ý tiếp tục" if decision == "approve" else "Từ chối / Dừng phương án này")
                db.add_job_step(
                    job_id,
                    "approval_decision",
                    f"Phản hồi của {display_user}: {chosen[:80]}",
                    chosen,
                    status="ok" if decision == "approve" else "rejected",
                )
                if post_user_msg:
                    umsg = db.add_message(
                        channel_id=job["channel_id"],
                        sender_type="user",
                        sender_id="user",
                        sender_name=display_user,
                        content=chosen,
                        sender_emoji="👤",
                        sender_color="#1e293b",
                    )
                    await ws_manager.broadcast("message", umsg)
                resume_text = chosen

            async with self._get_channel_lock(job["channel_id"]):
                if self.is_running(job["channel_id"]):
                    await self.stop_channel(job["channel_id"])
                self._cancel_flags[job["channel_id"]] = False
                self._active_jobs[job["channel_id"]] = job_id

                prior_ev = job.get("verification_evidence")
                task = asyncio.create_task(
                    self._run_conversation_turn(
                        channel=channel,
                        user_content=resume_text,
                        user_name=display_user,
                        job_id=job_id,
                        resume_agent_id=job.get("current_agent_id"),
                        approved_commands=approved_commands,
                        approved_actions=approved_actions,
                        prior_evidence=prior_ev if isinstance(prior_ev, dict) and prior_ev else None,
                    )
                )
                self._running_tasks[job["channel_id"]] = task
            return db.get_run_with_steps(job_id) or job

    async def resume_run(self, job_id: str, instruction: Optional[str] = None) -> Dict[str, Any]:
        """Resume an interrupted, cancelled, incomplete, or failed Run cleanly from Run Center."""
        job = db.get_job(job_id)
        if not job:
            raise ValueError("Không tìm thấy Run.")
        # Fail closed if this run's isolated worktree no longer exists
        self._resolve_job_workspace(job)
        channel = db.get_channel(job["channel_id"])
        if not channel:
            raise ValueError("Không tìm thấy kênh của Run.")

        settings = db.get_all_settings()
        display_user = settings.get("user_name", "Sếp")
        evidence = job.get("verification_evidence") or {}
        resume_agent_id = evidence.get("next_agent_id") or job.get("current_agent_id")

        prompt_parts: List[str] = []
        if evidence.get("last_verified_step"):
            prompt_parts.append(f"Bước đã xác minh trước đó: {evidence['last_verified_step']}")
        missing_reqs = evidence.get("missing_requirements") or []
        if missing_reqs:
            prompt_parts.append("Yêu cầu còn thiếu: " + "; ".join(str(m) for m in missing_reqs))
        if evidence.get("next_step"):
            prompt_parts.append(f"Bước tiếp theo cần làm: {evidence['next_step']}")
        user_inst = (instruction or "").strip()
        if user_inst:
            prompt_parts.append(f"Chỉ dẫn bổ sung từ {display_user}: {user_inst}")
        prompt_text = "\n".join(prompt_parts) if prompt_parts else "Tiếp tục hoàn thiện tác vụ đang dở ở trên."

        async with self._get_channel_lock(job["channel_id"]):
            if self.is_running(job["channel_id"]):
                await self.stop_channel(job["channel_id"])
            db.update_job(job_id, status="running", stage="executing", error_message="")
            db.add_job_step(job_id, "info", "Tiếp tục Run", prompt_text)
            await self._broadcast_run(job_id)

            self._cancel_flags[job["channel_id"]] = False
            self._active_jobs[job["channel_id"]] = job_id

            task = asyncio.create_task(
                self._run_conversation_turn(
                    channel=channel,
                    user_content=prompt_text,
                    user_name=display_user,
                    job_id=job_id,
                    resume_agent_id=resume_agent_id,
                    approved_commands=set(),
                    approved_actions=set(),
                    prior_evidence=evidence if isinstance(evidence, dict) else None,
                    resume_instruction=prompt_text,
                )
            )
            self._running_tasks[job["channel_id"]] = task
        return db.get_run_with_steps(job_id) or job

    def _find_and_mark_task_contract(
        self,
        job_id: str,
        agent_id: str,
        new_status: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        job = db.get_job(job_id)
        if not job:
            return None
        graph = list(job.get("task_graph") or [])
        if not graph:
            return None

        target_idx: Optional[int] = None
        for idx, item in enumerate(graph):
            if item.get("agent_id") == agent_id and item.get("status") in ("pending", "in_progress", "waiting_human"):
                target_idx = idx
                break
        if target_idx is None:
            for idx, item in enumerate(graph):
                if item.get("agent_id") == agent_id:
                    target_idx = idx
                    break
        if target_idx is None:
            return None

        if new_status:
            graph[target_idx] = {**graph[target_idx], "status": new_status}
            db.update_job(job_id, task_graph=graph)
        return graph[target_idx]

    async def _ask_teammate_internal(
        self,
        teammate_name: str,
        question: str,
        requester: Dict[str, Any],
        channel_id: str,
        user_name: str,
        workspace_override: Optional[Path] = None,
        parent_ctx: Optional[ToolExecutionContext] = None,
    ) -> str:
        all_agents = db.list_agents()
        target = None
        norm_req = _norm(teammate_name)
        for ag in all_agents:
            if not ag["is_active"] or ag["id"] == requester["id"]:
                continue
            if _norm(ag["name"]) == norm_req or _norm(ag["id"]) == norm_req:
                target = ag
                break
        if not target:
            return f"Không tìm thấy đồng đội tên '{teammate_name}'."

        # S03: Enforce least-privilege delegation (intersection of requester & target tools, zero inherited approvals)
        parent_contract = parent_ctx.task_contract if parent_ctx else None
        req_tools = get_effective_allowed_tools(requester, parent_contract)
        tgt_tools = get_effective_allowed_tools(target)
        delegated_tools = sorted((req_tools & tgt_tools) - {"ask_teammate"})
        delegated_target = {
            **target,
            "allowed_tools": delegated_tools,
            "strict_allowed_tools": True,
        }
        delegated_contract: Dict[str, Any] = {
            "task_id": str((parent_contract or {}).get("task_id", "")),
            "owned_paths": list((parent_contract or {}).get("owned_paths") or []),
            "allowed_tools": delegated_tools,
            "strict_allowed_tools": True,
            "max_tool_calls": min(6, int((parent_contract or {}).get("max_tool_calls") or 6)),
        }

        sys_prompt = build_system_instruction(delegated_target, all_agents, is_group=False, user_name=user_name)
        mini_history = [
            {
                "sender_type": "agent",
                "sender_name": f"{requester['name']} (đồng đội)",
                "content": f"Chào {target['name']}, mình cần hỏi nhanh để hỗ trợ {user_name}: {question}",
            }
        ]
        nested_ctx = _EvidenceTrackingToolContext(
            agent=delegated_target,
            channel_id=channel_id,
            job_id=parent_ctx.job_id if parent_ctx else None,
            workspace_override=workspace_override,
            approved_commands=set(),
            approved_actions=set(),
            task_contract=delegated_contract,
            ask_teammate_cb=None,
            on_task_cb=parent_ctx.on_task_cb if parent_ctx else None,
            on_files_cb=parent_ctx.on_files_cb if parent_ctx else None,
            on_run_cb=parent_ctx.on_run_cb if parent_ctx else None,
            is_cancelled_cb=lambda: bool(self._cancel_flags.get(channel_id)),
        )
        res = await invoke_agent_llm(delegated_target, sys_prompt, mini_history, nested_ctx, is_group=False)
        if parent_ctx is not None:
            if nested_ctx.created_artifacts:
                parent_ctx.created_artifacts.extend(nested_ctx.created_artifacts)
            if nested_ctx.tool_call_logs:
                parent_ctx.tool_call_logs.extend(nested_ctx.tool_call_logs)
            if hasattr(parent_ctx, "tool_executions") and nested_ctx.tool_executions:
                parent_ctx.tool_executions.extend(nested_ctx.tool_executions)
            if nested_ctx.waiting_human_question and not parent_ctx.waiting_human_question:
                parent_ctx.waiting_human_question = nested_ctx.waiting_human_question
        await ws_manager.broadcast("usage_updated", db.get_usage_summary())
        return res.text

    async def _run_single_agent(
        self,
        agent: Dict[str, Any],
        channel_id: str,
        is_group: bool,
        user_name: str,
        job_id: str,
        approved_commands: Set[str],
        approved_actions: Optional[Set[str]] = None,
        fix_context: Optional[Dict[str, Any]] = None,
        resume_instruction: Optional[str] = None,
    ) -> tuple[Optional[Dict[str, Any]], bool, Dict[str, Any]]:
        if self._cancel_flags.get(channel_id) or db.get_all_settings().get("paused"):
            return None, False, {}

        all_agents = db.list_agents()
        job = db.get_job(job_id) or {}
        branch_name = job.get("branch_name") or ""
        workspace_override = self._resolve_job_workspace(job)
        workflow_type = job.get("workflow_type") or "general"

        task_contract = self._find_and_mark_task_contract(job_id, agent["id"], "in_progress")

        stage = "planning" if agent["role"] == "leader" and int(job.get("turns_completed", 0)) == 0 else "executing"
        db.update_job(job_id, current_agent_id=agent["id"], stage=stage)
        await self._broadcast_run(job_id)

        async def _broadcast_typing(status_text: str) -> None:
            await ws_manager.broadcast(
                "typing",
                {
                    "channel_id": channel_id,
                    "agent": {
                        "id": agent["id"],
                        "name": agent["name"],
                        "role_title": agent["role_title"],
                        "avatar_emoji": agent["avatar_emoji"],
                        "color": agent["color"],
                    },
                    "status_text": status_text,
                },
            )

        await _broadcast_typing(f"{agent['name']} — {agent['role_title']} đang xử lý...")

        async def _on_task(t: Dict[str, Any]) -> None:
            await ws_manager.broadcast("task_updated", t)

        async def _on_files() -> None:
            await ws_manager.broadcast("files_updated", {"channel_id": channel_id})

        async def _on_run(r: Dict[str, Any]) -> None:
            await ws_manager.broadcast("job_updated", r)

        async def _ask_cb(tname: str, q: str, req_ag: Dict[str, Any]) -> str:
            return await self._ask_teammate_internal(
                tname,
                q,
                req_ag,
                channel_id,
                user_name,
                workspace_override=workspace_override,
                parent_ctx=tool_ctx,
            )

        tool_ctx = _EvidenceTrackingToolContext(
            agent=agent,
            channel_id=channel_id,
            job_id=job_id,
            workspace_override=workspace_override,
            approved_commands=approved_commands,
            task_contract=task_contract,
            approved_actions=approved_actions,
            ask_teammate_cb=_ask_cb,
            on_status_cb=_broadcast_typing,
            on_task_cb=_on_task,
            on_files_cb=_on_files,
            on_run_cb=_on_run,
            is_cancelled_cb=lambda: bool(self._cancel_flags.get(channel_id)),
        )

        history = db.list_messages(channel_id, limit=25)
        if resume_instruction and resume_instruction.strip():
            history = list(history) + [
                {
                    "sender_type": "user",
                    "sender_name": user_name,
                    "content": f"[Tiếp tục Run] {resume_instruction.strip()}",
                }
            ]
        ws_for_mem = workspace_override or get_workspace_dir()
        memory_block = await asyncio.to_thread(build_memory_prompt_block, ws_for_mem)
        sys_prompt = build_system_instruction(
            agent,
            all_agents,
            is_group=is_group,
            user_name=user_name,
            workflow_type=workflow_type,
            branch_name=branch_name,
            memory_block=memory_block,
            task_contract=task_contract,
            fix_context=fix_context,
        )

        try:
            res = await invoke_agent_llm(agent, sys_prompt, history, tool_ctx, is_group=is_group)
            latest_job = db.get_job(job_id) or {}
            new_tokens = int(latest_job.get("tokens_total", 0) or 0) + int(res.tokens_in or 0) + int(res.tokens_out or 0)
            new_cost = round(float(latest_job.get("cost_total", 0.0) or 0.0) + float(res.cost_usd or 0.0), 6)
            db.update_job(job_id, tokens_total=new_tokens, cost_total=new_cost)

            content_text = res.text
            if res.used_fallback:
                content_text += f"\n\n*Đã chuyển sang model dự phòng `{res.provider}/{res.model}`.*"

            saved = db.add_message(
                channel_id=channel_id,
                sender_type="agent",
                sender_id=agent["id"],
                sender_name=agent["name"],
                content=content_text,
                sender_emoji=agent["avatar_emoji"],
                sender_color=agent["color"],
                artifacts=res.artifacts,
                tool_calls=res.tool_calls,
                model_used=f"{res.provider}/{res.model}",
                tokens_in=res.tokens_in,
                tokens_out=res.tokens_out,
                cost_usd=res.cost_usd,
            )
            turn_evidence = _collect_turn_evidence(tool_ctx, res, job_id=job_id)
            turn_tests = turn_evidence.get("tests_run") or []
            latest_turn_test = turn_tests[-1] if turn_tests else None
            turn_test_failed = bool(
                latest_turn_test is not None
                and (not latest_turn_test.get("ok") or int(latest_turn_test.get("exit_code", 0)) != 0)
            )
            is_waiting = bool(tool_ctx.waiting_human_question)
            if is_waiting:
                contract_status = "waiting_human"
            elif turn_test_failed:
                contract_status = "needs_attention"
            else:
                contract_status = "completed"
            self._find_and_mark_task_contract(
                job_id,
                agent["id"],
                contract_status,
            )
            db.add_job_step(
                job_id=job_id,
                step_type="agent_reply",
                title=f"{agent['name']} đã phản hồi",
                detail=content_text[:320],
                agent_id=agent["id"],
                agent_name=agent["name"],
                status="waiting" if is_waiting else ("warning" if turn_test_failed else "ok"),
            )
            await ws_manager.broadcast("message", saved)
            await ws_manager.broadcast("usage_updated", db.get_usage_summary())
            await self._broadcast_run(job_id)
            return saved, is_waiting, turn_evidence

        except MissingKeyError:
            self._find_and_mark_task_contract(job_id, agent["id"], "failed")
            err_msg = db.add_message(
                channel_id=channel_id,
                sender_type="system",
                sender_id="system",
                sender_name="Hệ thống",
                content=(
                    f"**{agent['name']} chưa thể trả lời** vì chưa có API key cho `{agent['provider']}`.\n\n"
                    "Mở **Cài đặt** để nhập API key hoặc bật **Chế độ Demo**."
                ),
                sender_emoji="🔑",
                sender_color="#f59e0b",
            )
            await ws_manager.broadcast("message", err_msg)
            db.add_job_step(job_id, "error", f"Thiếu API key cho {agent['provider']}", status="error")
            db.update_job(job_id, status="failed", stage="failed", error_message="Missing API key")
            await self._broadcast_run(job_id)
            return None, False, {}

        except (QuotaExceededError, RateLimitError) as qerr:
            self._find_and_mark_task_contract(job_id, agent["id"], "failed")
            err_msg = db.add_message(
                channel_id=channel_id,
                sender_type="system",
                sender_id="system",
                sender_name="Cảnh báo Quota",
                content=f"**Giới hạn Quota / Rate Limit:** {qerr}",
                sender_emoji="🚦",
                sender_color="#ef4444",
            )
            await ws_manager.broadcast("message", err_msg)
            await ws_manager.broadcast("usage_updated", db.get_usage_summary())
            db.add_job_step(job_id, "error", "Chạm giới hạn Quota/Rate Limit", str(qerr)[:250], status="error")
            db.update_job(job_id, status="failed", stage="failed", error_message=str(qerr)[:200])
            await self._broadcast_run(job_id)
            return None, False, {}

        except asyncio.CancelledError:
            raise

        except Exception as exc:
            self._find_and_mark_task_contract(job_id, agent["id"], "failed")
            err_msg = db.add_message(
                channel_id=channel_id,
                sender_type="system",
                sender_id="system",
                sender_name="Lỗi AI",
                content=f"**{agent['name']} gặp sự cố khi gọi `{agent['provider']}/{agent['model']}`:**\n`{str(exc)[:300]}`",
                sender_emoji="⚠️",
                sender_color="#ef4444",
            )
            await ws_manager.broadcast("message", err_msg)
            await ws_manager.broadcast("usage_updated", db.get_usage_summary())
            db.add_job_step(job_id, "error", f"Lỗi gọi {agent['provider']}/{agent['model']}", str(exc)[:250], status="error")
            db.update_job(job_id, status="failed", stage="failed", error_message=str(exc)[:200])
            await self._broadcast_run(job_id)
            return None, False, {}

    async def _run_conversation_turn(
        self,
        channel: Dict[str, Any],
        user_content: str,
        user_name: str,
        job_id: str,
        resume_agent_id: Optional[str] = None,
        approved_commands: Optional[Set[str]] = None,
        approved_actions: Optional[Set[str]] = None,
        prior_evidence: Optional[Dict[str, Any]] = None,
        resume_instruction: Optional[str] = None,
    ) -> None:
        channel_id = channel["id"]
        is_group = channel["type"] == "group"
        settings = db.get_all_settings()
        max_turns = max(1, min(int(settings.get("max_chain_turns", 4)), 8))
        max_fix_retries = max(0, min(int(settings.get("max_fix_retries", 2)), 3))
        final_status = "completed"
        final_stage = "completed"
        approved_set = set(approved_commands or set())
        approved_actions_set = set(approved_actions or set()) | approved_set

        prior_ev = prior_evidence if isinstance(prior_evidence, dict) else {}
        evidence_state: Dict[str, Any] = {
            "files_changed": list(prior_ev.get("files_changed") or []),
            "tests_run": list(prior_ev.get("tests_run") or []),
            "sources_cited": list(prior_ev.get("sources_cited") or []),
            "pending_agents": [],
            "missing_requirements": [],
            "warnings": [],
            "last_verified_step": str(prior_ev.get("last_verified_step") or ""),
            "next_step": "",
            "next_agent_id": None,
            "latest_raw_test": None,
        }
        fix_attempts = 0
        fix_context: Optional[Dict[str, Any]] = None
        active_agents: List[Dict[str, Any]] = []
        turns_done = 0
        prior_turns = int((db.get_job(job_id) or {}).get("turns_completed", 0) or 0) if (resume_agent_id or prior_evidence is not None) else 0

        try:
            all_agents = db.list_agents()
            active_agents = [a for a in all_agents if a["is_active"]]
            if not active_agents:
                return

            if not is_group:
                target_agent = db.get_agent(channel["agent_id"]) if channel.get("agent_id") else active_agents[0]
                if target_agent:
                    while turns_done < max_turns:
                        if self._cancel_flags.get(channel_id) or db.get_all_settings().get("paused"):
                            final_status = "cancelled"
                            final_stage = "cancelled"
                            break
                        active_fix_ctx = fix_context
                        fix_context = None
                        saved, waiting, turn_ev = await self._run_single_agent(
                            target_agent,
                            channel_id,
                            is_group=False,
                            user_name=user_name,
                            job_id=job_id,
                            approved_commands=approved_set,
                            approved_actions=approved_actions_set,
                            fix_context=active_fix_ctx,
                            resume_instruction=resume_instruction if turns_done == 0 else None,
                        )
                        if waiting:
                            final_status = "waiting_human"
                            final_stage = "waiting_approval"
                            break
                        if not saved:
                            final_status = "failed"
                            final_stage = "failed"
                            break
                        turns_done += 1
                        db.update_job(job_id, turns_completed=prior_turns + turns_done)
                        _merge_evidence(evidence_state, turn_ev)
                        turn_tests = turn_ev.get("tests_run") or []
                        latest_turn_test = turn_tests[-1] if turn_tests else None
                        turn_test_failed = bool(
                            latest_turn_test is not None
                            and (not latest_turn_test.get("ok") or int(latest_turn_test.get("exit_code", 0)) != 0)
                        )
                        if turn_test_failed and fix_attempts < max_fix_retries and turns_done < max_turns:
                            fix_attempts += 1
                            fix_context = {
                                "attempt": fix_attempts,
                                "max_retries": max_fix_retries,
                                "reason": "test_failure",
                                "failed_test": latest_turn_test,
                                "files_changed": list(evidence_state["files_changed"]),
                            }
                            db.add_job_step(
                                job_id,
                                "retry",
                                f"Tự động sửa lỗi test ({fix_attempts}/{max_fix_retries}) -> {target_agent['name']}",
                                f"{latest_turn_test.get('command', 'test')} (exit {latest_turn_test.get('exit_code', 1)})",
                                agent_id=target_agent["id"],
                                agent_name=target_agent["name"],
                                status="warning",
                            )
                            continue
                        break
                return

            mentioned = extract_mentioned_agents(user_content, active_agents)
            if resume_agent_id:
                resumed = next((a for a in active_agents if a["id"] == resume_agent_id), None)
                queue: List[Dict[str, Any]] = [resumed] if resumed else [active_agents[0]]
                for p_name in prior_ev.get("pending_agents") or []:
                    p_norm = _norm(str(p_name))
                    extra = next(
                        (a for a in active_agents if (_norm(a["name"]) == p_norm or _norm(a["id"]) == p_norm) and a["id"] not in {q["id"] for q in queue}),
                        None,
                    )
                    if extra:
                        queue.append(extra)
            elif mentioned:
                queue = list(mentioned)
            else:
                job_data = db.get_job(job_id) or {}
                task_graph = job_data.get("task_graph") or []
                agents_by_id = {a["id"]: a for a in active_agents}
                planned_queue: List[Dict[str, Any]] = []
                for tc in task_graph:
                    ag = agents_by_id.get(tc.get("agent_id", ""))
                    if ag and ag["id"] not in {q["id"] for q in planned_queue}:
                        planned_queue.append(ag)
                if planned_queue:
                    queue = planned_queue
                else:
                    leader = next((a for a in active_agents if a["role"] == "leader"), active_agents[0])
                    queue = [leader]

            spoken_ids: List[str] = []
            coder_agent = next(
                (
                    a
                    for a in active_agents
                    if str(a.get("role", "")).lower() == "coder" or str(a.get("id", "")).lower() == "coder"
                ),
                None,
            )

            while queue and turns_done < max_turns:
                if self._cancel_flags.get(channel_id) or db.get_all_settings().get("paused"):
                    final_status = "cancelled"
                    final_stage = "cancelled"
                    break

                current_agent = queue.pop(0)
                active_fix_ctx = fix_context
                fix_context = None
                saved_msg, waiting, turn_ev = await self._run_single_agent(
                    current_agent,
                    channel_id,
                    is_group=True,
                    user_name=user_name,
                    job_id=job_id,
                    approved_commands=approved_set,
                    approved_actions=approved_actions_set,
                    fix_context=active_fix_ctx,
                    resume_instruction=resume_instruction if turns_done == 0 else None,
                )
                if waiting:
                    final_status = "waiting_human"
                    final_stage = "waiting_approval"
                    break
                if not saved_msg:
                    final_status = "failed"
                    final_stage = "failed"
                    break

                turns_done += 1
                db.update_job(job_id, turns_completed=prior_turns + turns_done)
                spoken_ids.append(current_agent["id"])
                _merge_evidence(evidence_state, turn_ev)

                # Also refresh changed files from worktree if active so fix_context knows full diff
                cur_job = db.get_job(job_id) or {}
                if cur_job.get("worktree_path"):
                    wt_snap = await asyncio.to_thread(
                        wt.get_worktree_diff, cur_job["worktree_path"], cur_job.get("branch_name", "")
                    )
                    for wf in wt_snap.get("files") or []:
                        if isinstance(wf, dict) and wf.get("path"):
                            _append_unique(evidence_state["files_changed"], str(wf["path"]))

                turn_tests = turn_ev.get("tests_run") or []
                latest_turn_test = turn_tests[-1] if turn_tests else None
                turn_test_failed = bool(
                    latest_turn_test is not None
                    and (not latest_turn_test.get("ok") or int(latest_turn_test.get("exit_code", 0)) != 0)
                )

                next_mentions = extract_mentioned_agents(
                    saved_msg["content"], active_agents, exclude_id=current_agent["id"]
                )
                is_reviewer = (
                    str(current_agent.get("role", "")).lower() in ("reviewer", "qa")
                    or str(current_agent.get("id", "")).lower() in ("reviewer", "qa")
                )
                mentions_coder = bool(coder_agent and any(m["id"] == coder_agent["id"] for m in next_mentions))
                review_requests_fix = bool(_REVIEW_REWORK_RE.search(saved_msg.get("content") or ""))

                requeued_ids: Set[str] = set()

                if is_reviewer and (mentions_coder or review_requests_fix or turn_test_failed) and coder_agent and coder_agent["id"] != current_agent["id"]:
                    if fix_attempts < max_fix_retries and turns_done < max_turns:
                        fix_attempts += 1
                        latest_fail = (
                            latest_turn_test
                            if turn_test_failed
                            else (
                                evidence_state["tests_run"][-1]
                                if evidence_state["tests_run"] and not evidence_state["tests_run"][-1].get("ok")
                                else None
                            )
                        )
                        fix_context = {
                            "attempt": fix_attempts,
                            "max_retries": max_fix_retries,
                            "reason": "reviewer_feedback",
                            "reviewer_name": current_agent["name"],
                            "feedback_excerpt": (saved_msg.get("content") or "")[:800],
                            "failed_test": latest_fail,
                            "files_changed": list(evidence_state["files_changed"]),
                        }
                        db.add_job_step(
                            job_id,
                            "retry",
                            f"Yêu cầu sửa lại ({fix_attempts}/{max_fix_retries}) -> {coder_agent['name']}",
                            (saved_msg.get("content") or "")[:300],
                            agent_id=current_agent["id"],
                            agent_name=current_agent["name"],
                            status="warning",
                        )
                        queue = [coder_agent, current_agent] + [
                            a for a in queue if a["id"] not in (coder_agent["id"], current_agent["id"])
                        ]
                        requeued_ids.update((coder_agent["id"], current_agent["id"]))
                    elif fix_attempts >= max_fix_retries:
                        final_status = "needs_attention"
                        final_stage = "needs_attention"
                        evidence_state["next_agent_id"] = coder_agent["id"]
                        evidence_state["next_step"] = "Sửa lại theo phản hồi của Reviewer và chạy lại kiểm thử"
                        _append_unique(
                            evidence_state["missing_requirements"],
                            f"Reviewer yêu cầu sửa lại nhưng đã đạt giới hạn {max_fix_retries} lần thử tự động",
                        )
                        break
                    else:
                        final_status = "incomplete"
                        final_stage = "needs_attention"
                        _append_unique(evidence_state["pending_agents"], coder_agent["name"])
                        evidence_state["next_agent_id"] = coder_agent["id"]
                        evidence_state["next_step"] = f"Sửa lại theo phản hồi của {current_agent['name']} và kiểm tra lại"
                        _append_unique(
                            evidence_state["missing_requirements"],
                            "Reviewer yêu cầu sửa lại nhưng đã hết lượt phối hợp",
                        )
                        db.add_job_step(
                            job_id,
                            "info",
                            f"Đã đạt giới hạn {max_turns} lượt phối hợp khi Reviewer yêu cầu sửa lại",
                            f"Cần {coder_agent['name']} sửa lại theo góp ý của {current_agent['name']}.",
                            agent_id=current_agent["id"],
                            agent_name=current_agent["name"],
                            status="warning",
                        )
                        break

                elif not is_reviewer and turn_test_failed:
                    fix_target = coder_agent or current_agent
                    if fix_attempts < max_fix_retries and turns_done < max_turns:
                        fix_attempts += 1
                        fix_context = {
                            "attempt": fix_attempts,
                            "max_retries": max_fix_retries,
                            "reason": "test_failure",
                            "failed_test": latest_turn_test,
                            "files_changed": list(evidence_state["files_changed"]),
                        }
                        db.add_job_step(
                            job_id,
                            "retry",
                            f"Tự động sửa lỗi test ({fix_attempts}/{max_fix_retries}) -> {fix_target['name']}",
                            f"{latest_turn_test.get('command', 'test')} (exit {latest_turn_test.get('exit_code', 1)}): {(latest_turn_test.get('output_excerpt') or '')[:240]}",
                            agent_id=fix_target["id"],
                            agent_name=fix_target["name"],
                            status="warning",
                        )
                        queue = [fix_target] + [a for a in queue if a["id"] != fix_target["id"]]
                        requeued_ids.add(fix_target["id"])
                    elif fix_attempts >= max_fix_retries:
                        final_status = "needs_attention"
                        final_stage = "needs_attention"
                        break

                queued_ids = {a["id"] for a in queue}
                for nm in next_mentions:
                    if nm["id"] not in spoken_ids and nm["id"] not in queued_ids and nm["id"] not in requeued_ids:
                        queue.append(nm)
                        queued_ids.add(nm["id"])

                if queue and turns_done < max_turns:
                    await asyncio.sleep(0.3)

            if final_status == "completed" and queue and turns_done >= max_turns:
                remaining = ", ".join(a["name"] for a in queue)
                final_status = "incomplete"
                final_stage = "needs_attention"
                evidence_state["pending_agents"] = [a["name"] for a in queue]
                evidence_state["next_agent_id"] = queue[0]["id"]
                evidence_state["next_step"] = f"Tiếp tục lượt cho {queue[0]['name']}"
                _append_unique(
                    evidence_state["missing_requirements"],
                    f"Hết lượt phối hợp; còn thành viên chưa chạy: {remaining}",
                )
                db.add_job_step(
                    job_id,
                    "info",
                    f"Đã đạt giới hạn {max_turns} lượt phối hợp",
                    f"Còn thành viên đang chờ chưa kịp phản hồi: {remaining}",
                    status="warning",
                )

        except asyncio.CancelledError:
            final_status = "cancelled"
            final_stage = "cancelled"
            final_error_msg = ""
        except Exception as exc:
            final_status = "failed"
            final_stage = "failed"
            final_error_msg = str(exc)[:500]
            db.add_job_step(job_id, "error", "Run dừng do lỗi thực thi", final_error_msg, status="error")
        finally:
            current_task = asyncio.current_task()
            if self._running_tasks.get(channel_id) is current_task:
                self._active_jobs.pop(channel_id, None)
                self._running_tasks.pop(channel_id, None)
            existing = db.get_job(job_id)
            if existing and existing["status"] == "running":
                if final_status in ("completed", "incomplete", "needs_attention"):
                    diff_info: Dict[str, Any] = {}
                    if existing.get("worktree_path") and Path(existing["worktree_path"]).exists():
                        diff_info = await asyncio.to_thread(
                            wt.get_worktree_diff, existing["worktree_path"], existing.get("branch_name", "")
                        )
                    try:
                        work_dir = self._resolve_job_workspace(existing)
                    except RuntimeError:
                        work_dir = Path(existing["workspace_path"]) if existing.get("workspace_path") else get_workspace_dir()
                    detected_cmds = await asyncio.to_thread(detect_test_commands, work_dir)
                    latest_settings = db.get_all_settings() or settings
                    is_demo_mode = bool(latest_settings.get("demo_mode"))

                    final_status, final_stage, verification_evidence = _evaluate_evidence_gate(
                        existing=existing,
                        final_status=final_status,
                        final_stage=final_stage,
                        evidence_state=evidence_state,
                        active_agents=active_agents,
                        turns_done=turns_done,
                        fix_attempts=fix_attempts,
                        max_fix_retries=max_fix_retries,
                        is_demo_mode=is_demo_mode,
                        diff_info=diff_info,
                        detected_cmds=detected_cmds,
                    )

                    update_kwargs: Dict[str, Any] = {
                        "status": final_status,
                        "stage": final_stage,
                        "verification_evidence": verification_evidence,
                    }
                    if evidence_state.get("latest_raw_test"):
                        update_kwargs["test_summary"] = evidence_state["latest_raw_test"]
                    elif verification_evidence["tests_run"] and not existing.get("test_summary"):
                        update_kwargs["test_summary"] = verification_evidence["tests_run"][-1]

                    if final_status == "ready_to_merge":
                        db.add_job_step(
                            job_id,
                            "verify",
                            f"Sẵn sàng duyệt Diff ({len(diff_info.get('files') or verification_evidence['files_changed'])} file thay đổi)",
                            "Mở tab Run Center để xem diff và bấm 'Duyệt & Merge vào nhánh chính'.",
                            status="waiting",
                        )
                    elif final_status in ("needs_attention", "incomplete"):
                        detail_msg = "; ".join(verification_evidence["missing_requirements"]) or verification_evidence["next_step"]
                        db.add_job_step(
                            job_id,
                            "verify",
                            "Evidence Gate chưa đạt — cần chú ý" if final_status == "needs_attention" else "Chưa hoàn tất toàn bộ thành viên",
                            detail_msg,
                            status="warning",
                        )
                    else:
                        db.add_job_step(
                            job_id,
                            "verify",
                            "Evidence Gate đạt",
                            verification_evidence["last_verified_step"] or "Đã xác minh hoàn tất.",
                            status="ok",
                        )

                    db.update_job(job_id, **update_kwargs)
                else:
                    if final_status == "failed" and locals().get("final_error_msg"):
                        db.update_job(job_id, status=final_status, stage=final_stage, error_message=locals()["final_error_msg"])
                    else:
                        db.update_job(job_id, status=final_status, stage=final_stage)
            await self._broadcast_run(job_id)
            await ws_manager.broadcast(
                "typing", {"channel_id": channel_id, "agent": None, "status_text": ""}
            )


orchestrator = TeamOrchestrator()
