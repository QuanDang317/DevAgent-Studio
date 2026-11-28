import hashlib
import ipaddress
import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Set
from urllib.parse import urlparse

from backend.config import get_env_value

RiskLevel = Literal["LOW", "MEDIUM", "HIGH"]
DecisionType = Literal["allow", "require_approval", "deny"]


@dataclass
class PermissionDecision:
    decision: DecisionType
    risk_level: RiskLevel
    reason: str = ""
    approval_key: str = ""


DEFAULT_DANGEROUS_PATTERNS: List[str] = [
    r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+[/\\]",
    r"\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+[/\\]",
    r"\bformat\s+[a-z]:",
    r"\bformat-volume\b",
    r"\bshutdown\b",
    r"\brestart-computer\b",
    r"\bstop-computer\b",
    r"\bdel\s+[^&\n]*\s+/s\b",
    r"\bdel\s+/[sqf]+.*[a-z]:\\",
    r"\b(rd|rmdir)\s+[^&\n]*\s+/s\b",
    r"\brmdir\s+/s\s+/q\s+[a-z]:\\",
    r"\bremove-item\b.*-recurse.*-force.*[a-z]:\\",
    r"\bmkfs\b",
    r"\bgit\s+push\s+.*(?:--force(?:-with-lease)?|-f)\b",
]

DEFAULT_APPROVAL_REQUIRED_PATTERNS: List[tuple[str, str]] = [
    (r"\bpip\s+install\b", "Cài đặt gói Python mới"),
    (r"\bnpm\s+(install|i|uninstall)\b", "Cài đặt/gỡ gói npm"),
    (r"\b(pnpm|yarn)\s+(add|install|remove)\b", "Thay đổi gói Node"),
    (r"\bgit\s+push\b", "Đẩy code lên remote Git"),
    (r"\bgit\s+reset\b", "Reset lịch sử Git"),
    (r"\b(rm|del|rmdir|remove-item)\b", "Xóa file/thư mục bằng lệnh shell"),
    (r"\b(mv|move-item)\b", "Di chuyển/đổi tên file bằng lệnh shell"),
    (r"\b(python|python3|py|node|powershell|pwsh|cmd|bash|sh)\b", "Chạy trình thông dịch hoặc shell con"),
    (r"\b(curl|wget|invoke-webrequest|iwr|irm)\b", "Truy cập mạng bằng lệnh shell"),
    (r"\b(taskkill|stop-process|reg|sc)\b", "Tác động tiến trình hoặc cấu hình hệ thống"),
    (r"\.env\b", "Truy cập file .env nhạy cảm"),
    (r"\.\.[/\\]", "Tham chiếu đường dẫn cha bên ngoài thư mục hiện tại"),
]


TOOL_CATALOG: Dict[str, Dict[str, Any]] = {
    "list_files": {
        "name": "list_files",
        "risk_level": "LOW",
        "category": "filesystem",
        "label": "Liệt kê file",
        "description": "Xem danh sách file và thư mục trong Workspace.",
    },
    "read_file": {
        "name": "read_file",
        "risk_level": "LOW",
        "category": "filesystem",
        "label": "Đọc file",
        "description": "Đọc nội dung file trong Workspace.",
    },
    "read_file_lines": {
        "name": "read_file_lines",
        "risk_level": "LOW",
        "category": "filesystem",
        "label": "Đọc theo dòng",
        "description": "Đọc một khoảng dòng cụ thể trong file Workspace.",
    },
    "grep_search": {
        "name": "grep_search",
        "risk_level": "LOW",
        "category": "filesystem",
        "label": "Tìm kiếm nội dung",
        "description": "Tìm chuỗi hoặc regex trong các file của Workspace.",
    },
    "inspect_sqlite": {
        "name": "inspect_sqlite",
        "risk_level": "LOW",
        "category": "data",
        "label": "Soi schema SQLite",
        "description": "Kiểm tra bảng, schema và dữ liệu đọc-only trên file SQLite.",
    },
    "project_memory_read": {
        "name": "project_memory_read",
        "risk_level": "LOW",
        "category": "memory",
        "label": "Đọc Project Memory",
        "description": "Đọc bộ nhớ dài hạn đã ghi nhận của dự án.",
    },
    "write_file": {
        "name": "write_file",
        "risk_level": "MEDIUM",
        "category": "filesystem",
        "label": "Ghi file",
        "description": "Tạo mới hoặc ghi đè file trong Workspace.",
    },
    "edit_file": {
        "name": "edit_file",
        "risk_level": "MEDIUM",
        "category": "filesystem",
        "label": "Sửa file",
        "description": "Chỉnh sửa một phần nội dung file trong Workspace.",
    },
    "create_task": {
        "name": "create_task",
        "risk_level": "MEDIUM",
        "category": "coordination",
        "label": "Tạo task Kanban",
        "description": "Tạo task mới trên bảng Kanban của team.",
    },
    "ask_human": {
        "name": "ask_human",
        "risk_level": "MEDIUM",
        "category": "coordination",
        "label": "Hỏi người dùng",
        "description": "Tạm dừng và hỏi người dùng quyết định/duyệt phương án.",
    },
    "ask_teammate": {
        "name": "ask_teammate",
        "risk_level": "MEDIUM",
        "category": "coordination",
        "label": "Hỏi đồng đội",
        "description": "Trao đổi trực tiếp với thành viên AI khác trong team.",
    },
    "run_tests": {
        "name": "run_tests",
        "risk_level": "MEDIUM",
        "category": "execution",
        "label": "Chạy kiểm thử",
        "description": "Chạy lệnh test đã cấu hình an toàn trong Workspace.",
    },
    "project_memory_write": {
        "name": "project_memory_write",
        "risk_level": "MEDIUM",
        "category": "memory",
        "label": "Ghi Project Memory",
        "description": "Lưu ghi chú kiến trúc, quyết định hoặc lỗi đã biết vào Project Memory.",
    },
    "delete_file": {
        "name": "delete_file",
        "risk_level": "HIGH",
        "category": "filesystem",
        "label": "Xóa file",
        "description": "Xóa file khỏi Workspace (cần duyệt trước).",
    },
    "run_shell_command": {
        "name": "run_shell_command",
        "risk_level": "HIGH",
        "category": "execution",
        "label": "Chạy lệnh Shell",
        "description": "Thực thi lệnh shell trong Workspace.",
    },
    "http_request": {
        "name": "http_request",
        "risk_level": "HIGH",
        "category": "network",
        "label": "Gọi HTTP Request",
        "description": "Gửi HTTP request tới API local hoặc host bên ngoài đã duyệt.",
    },
    "read_document": {
        "name": "read_document",
        "risk_level": "LOW",
        "category": "docs",
        "label": "Đọc tài liệu PDF/Word/Excel",
        "description": "Đọc và trích xuất nội dung có cấu trúc từ PDF, Word (.docx), Excel (.xlsx), Markdown hoặc mã nguồn.",
    },
    "export_docx_report": {
        "name": "export_docx_report",
        "risk_level": "MEDIUM",
        "category": "docs",
        "label": "Xuất báo cáo Word (.docx)",
        "description": "Chuyển nội dung Markdown thành file Word (.docx) định dạng chuẩn trong Workspace.",
    },
    "search_knowledge": {
        "name": "search_knowledge",
        "risk_level": "LOW",
        "category": "rag",
        "label": "Tìm kiếm RAG (Hybrid)",
        "description": "Tìm kiếm ngữ nghĩa kết hợp BM25 trên codebase và tài liệu đã lập chỉ mục trong Workspace.",
    },
    "profile_dataset": {
        "name": "profile_dataset",
        "risk_level": "LOW",
        "category": "data",
        "label": "Soi cấu trúc Dataset",
        "description": "Thống kê schema, kiểu dữ liệu, null, min/max/mean/median và dữ liệu mẫu của CSV/Excel/Parquet/JSON.",
    },
    "query_dataset_sql": {
        "name": "query_dataset_sql",
        "risk_level": "MEDIUM",
        "category": "data",
        "label": "Truy vấn SQL trên Dataset (DuckDB)",
        "description": "Chạy truy vấn DuckDB SQL chỉ-đọc trên file dữ liệu và có thể xuất kết quả ra file trong Workspace.",
    },
    "run_data_script": {
        "name": "run_data_script",
        "risk_level": "HIGH",
        "category": "data",
        "label": "Chạy script phân tích & vẽ biểu đồ",
        "description": "Thực thi script Python (.py) phân tích dữ liệu / vẽ biểu đồ (cần duyệt trước).",
    },
    "transform_image": {
        "name": "transform_image",
        "risk_level": "MEDIUM",
        "category": "media",
        "label": "Chỉnh sửa / Nén ảnh (Pillow)",
        "description": "Chỉnh kích thước, cắt, chuyển định dạng, tạo thumbnail, đóng watermark hoặc ghép lưới ảnh cục bộ bằng Pillow.",
    },
    "generate_image": {
        "name": "generate_image",
        "risk_level": "MEDIUM",
        "category": "media",
        "label": "Tạo ảnh minh họa (Gemini)",
        "description": "Tạo hoặc chỉnh sửa ảnh minh họa bằng Gemini (Nano Banana 2.1) và lưu vào Workspace.",
    },
    "generate_speech_tts": {
        "name": "generate_speech_tts",
        "risk_level": "MEDIUM",
        "category": "media",
        "label": "Tạo giọng đọc TTS (Gemini)",
        "description": "Tổng hợp giọng đọc tự nhiên (.wav) từ văn bản bằng Gemini 3.8 TTS.",
    },
    "process_media_ffmpeg": {
        "name": "process_media_ffmpeg",
        "risk_level": "HIGH",
        "category": "media",
        "label": "Xử lý Video/Audio (FFmpeg)",
        "description": "Cắt, nén video, tách âm thanh, gắn phụ đề hoặc tạo slideshow bằng FFmpeg (cần duyệt trước).",
    },
}


DEFAULT_ROLE_TOOLS: Dict[str, List[str]] = {
    "leader": [
        "list_files",
        "read_file",
        "read_file_lines",
        "grep_search",
        "inspect_sqlite",
        "project_memory_read",
        "project_memory_write",
        "write_file",
        "create_task",
        "ask_human",
        "ask_teammate",
        "run_tests",
        "read_document",
        "search_knowledge",
        "profile_dataset",
        "export_docx_report",
        "generate_image",
        "transform_image",
    ],
    "research": [
        "list_files",
        "read_file",
        "read_file_lines",
        "grep_search",
        "inspect_sqlite",
        "project_memory_read",
        "project_memory_write",
        "write_file",
        "create_task",
        "ask_human",
        "ask_teammate",
        "read_document",
        "search_knowledge",
        "profile_dataset",
        "query_dataset_sql",
        "export_docx_report",
    ],
    "content": [
        "list_files",
        "read_file",
        "read_file_lines",
        "grep_search",
        "project_memory_read",
        "project_memory_write",
        "write_file",
        "edit_file",
        "create_task",
        "ask_human",
        "ask_teammate",
        "read_document",
        "search_knowledge",
        "export_docx_report",
        "generate_image",
        "transform_image",
        "generate_speech_tts",
    ],
    "coder": list(TOOL_CATALOG.keys()),
    "reviewer": [
        "list_files",
        "read_file",
        "read_file_lines",
        "grep_search",
        "inspect_sqlite",
        "project_memory_read",
        "project_memory_write",
        "write_file",
        "create_task",
        "ask_human",
        "ask_teammate",
        "run_tests",
        "read_document",
        "search_knowledge",
        "profile_dataset",
        "query_dataset_sql",
    ],
    "custom": [
        "list_files",
        "read_file",
        "read_file_lines",
        "grep_search",
        "project_memory_read",
        "write_file",
        "edit_file",
        "create_task",
        "ask_human",
        "ask_teammate",
        "read_document",
        "search_knowledge",
        "profile_dataset",
        "transform_image",
    ],
}


_SENSITIVE_KEY_RE = re.compile(r"(key|secret|token|password|auth|cookie)", re.IGNORECASE)


_DRIVE_PREFIX_RE = re.compile(r"^[a-zA-Z]:")


def _normalize_rel_path(rel_path: str) -> str:
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or _DRIVE_PREFIX_RE.match(raw):
        return ""
    norm = posixpath.normpath(raw)
    if norm == ".":
        return "."
    if norm == ".." or norm.startswith("../"):
        return norm
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _canonical_digest(payload: Any) -> str:
    """Compute a deterministic short SHA-256 digest of structured arguments."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _file_content_digest(rel_path: str, workspace_override: Optional[Path]) -> str:
    """Compute a short SHA-256 digest of a workspace file so script edits invalidate old approvals."""
    if not rel_path or workspace_override is None:
        return "unscoped"
    try:
        ws = workspace_override.resolve()
        target = (ws / rel_path).resolve()
        if not target.is_relative_to(ws) or not target.exists() or not target.is_file():
            return "missing"
        return hashlib.sha256(target.read_bytes()).hexdigest()[:16]
    except OSError:
        return "unreadable"


def get_effective_allowed_tools(
    agent: Dict[str, Any],
    task_contract: Optional[Dict[str, Any]] = None,
) -> Set[str]:
    raw_allowed = agent.get("allowed_tools")
    strict_agent = bool(agent.get("strict_allowed_tools", False))
    if isinstance(raw_allowed, (list, set, tuple)) and (len(raw_allowed) > 0 or strict_agent):
        allowed = {str(t) for t in raw_allowed}
    else:
        role = str(agent.get("role", "custom") or "custom").lower()
        allowed = set(DEFAULT_ROLE_TOOLS.get(role, DEFAULT_ROLE_TOOLS["custom"]))

    if task_contract:
        contract_tools = task_contract.get("allowed_tools")
        strict_contract = bool(task_contract.get("strict_allowed_tools", False))
        if isinstance(contract_tools, (list, set, tuple)) and (len(contract_tools) > 0 or strict_contract):
            allowed &= {str(t) for t in contract_tools}
    return allowed


def is_path_within_owned(rel_path: str, owned_paths: List[str]) -> bool:
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or _DRIVE_PREFIX_RE.match(raw):
        return False
    norm_rel = _normalize_rel_path(raw)
    if not norm_rel or norm_rel == ".." or norm_rel.startswith("../"):
        return False
    if not owned_paths:
        return True
    for entry in owned_paths:
        raw_entry = (str(entry) or "").strip().replace("\\", "/")
        if not raw_entry or raw_entry.startswith("/") or _DRIVE_PREFIX_RE.match(raw_entry):
            continue
        norm_owned = _normalize_rel_path(raw_entry).rstrip("/")
        if not norm_owned or norm_owned == ".." or norm_owned.startswith("../"):
            continue
        if norm_owned == ".":
            return True
        if norm_rel == norm_owned or norm_rel.startswith(norm_owned + "/"):
            return True
    return False


def _is_blocked_private_or_metadata_host(host: str) -> bool:
    lowered = host.lower().strip("[]")
    if lowered in {"0.0.0.0", "metadata.google.internal", "metadata"}:
        return True
    if lowered.startswith(("169.254.", "10.", "192.168.")):
        return True
    try:
        ip = ipaddress.ip_address(lowered)
        if ip.is_loopback:
            return lowered not in {"127.0.0.1", "::1"}
        return bool(
            ip.is_private
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return False


def evaluate_tool_permission(
    agent: Dict[str, Any],
    tool_name: str,
    arguments: Dict[str, Any],
    *,
    task_contract: Optional[Dict[str, Any]] = None,
    tool_calls_used: int = 0,
    approved_actions: Optional[Set[str]] = None,
    dangerous_patterns: Optional[List[str]] = None,
    approval_patterns: Optional[List[tuple[str, str]]] = None,
    workspace_override: Optional[Path] = None,
) -> PermissionDecision:
    if tool_name not in TOOL_CATALOG:
        return PermissionDecision(
            decision="deny",
            risk_level="HIGH",
            reason=f"Tool '{tool_name}' không tồn tại trong TOOL_CATALOG.",
        )

    catalog_risk: RiskLevel = TOOL_CATALOG[tool_name]["risk_level"]

    if task_contract:
        max_calls = task_contract.get("max_tool_calls")
        if isinstance(max_calls, int) and max_calls > 0 and tool_calls_used >= max_calls:
            return PermissionDecision(
                decision="deny",
                risk_level=catalog_risk,
                reason="Đã vượt giới hạn max_tool_calls của Task Contract.",
            )

    allowed_tools = get_effective_allowed_tools(agent, task_contract)
    if tool_name not in allowed_tools:
        return PermissionDecision(
            decision="deny",
            risk_level=catalog_risk,
            reason=f"Agent '{agent.get('name', agent.get('id', ''))}' không được cấp quyền dùng tool '{tool_name}'.",
        )

    args = arguments or {}
    if task_contract and tool_name in {"write_file", "edit_file", "delete_file", "export_docx_report"}:
        owned_paths = task_contract.get("owned_paths") or []
        raw_path = str(args.get("path", "")).strip()
        if tool_name == "export_docx_report" and raw_path and not raw_path.lower().endswith(".docx"):
            raw_path = f"{raw_path}.docx"
        if owned_paths and not is_path_within_owned(raw_path, owned_paths):
            return PermissionDecision(
                decision="deny",
                risk_level=catalog_risk,
                reason=f"Đường dẫn '{raw_path}' nằm ngoài owned_paths của Task Contract.",
            )

    if task_contract and tool_name == "query_dataset_sql":
        owned_paths = task_contract.get("owned_paths") or []
        export_rel_path = str(args.get("export_rel_path", "")).strip()
        if export_rel_path and owned_paths and not is_path_within_owned(export_rel_path, owned_paths):
            return PermissionDecision(
                decision="deny",
                risk_level=catalog_risk,
                reason=f"Đường dẫn xuất '{export_rel_path}' nằm ngoài owned_paths của Task Contract.",
            )

    if task_contract and tool_name in {
        "transform_image",
        "generate_image",
        "generate_speech_tts",
        "process_media_ffmpeg",
    }:
        owned_paths = task_contract.get("owned_paths") or []
        if owned_paths:
            raw_out = str(args.get("output_path", "")).strip()
            if tool_name == "generate_image":
                out_norm = (raw_out or "assets/generated.png").replace("\\", "/")
                if posixpath.splitext(out_norm.lower())[1] not in {".png", ".jpg", ".jpeg", ".webp"}:
                    out_norm = f"{out_norm}.png"
            elif tool_name == "generate_speech_tts":
                out_norm = (raw_out or "assets/voiceover.wav").replace("\\", "/")
                if not out_norm.lower().endswith(".wav"):
                    out_norm = f"{out_norm}.wav"
            else:
                out_norm = raw_out
            if not is_path_within_owned(out_norm, owned_paths):
                return PermissionDecision(
                    decision="deny",
                    risk_level=catalog_risk,
                    reason=f"Đường dẫn đầu ra '{out_norm}' nằm ngoài owned_paths của Task Contract.",
                )

    approved = approved_actions or set()

    if tool_name == "process_media_ffmpeg":
        operation = str(args.get("operation", "")).strip()
        norm_out = _normalize_rel_path(str(args.get("output_path", "")))
        args_digest = _canonical_digest(args)
        approval_key = f"media_ffmpeg:{operation}:{norm_out}:{args_digest}"
        if approval_key in approved:
            return PermissionDecision(
                decision="allow",
                risk_level="HIGH",
                reason="Đã được duyệt xử lý Video/Audio bằng FFmpeg.",
                approval_key=approval_key,
            )
        return PermissionDecision(
            decision="require_approval",
            risk_level="HIGH",
            reason="Xử lý Video/Audio bằng FFmpeg cần người dùng phê duyệt",
            approval_key=approval_key,
        )

    if tool_name == "run_data_script":
        norm_script_path = _normalize_rel_path(str(args.get("script_path") or args.get("path") or ""))
        script_digest = _file_content_digest(norm_script_path, workspace_override)
        approval_key = f"run_data_script:{norm_script_path}:{script_digest}"
        if approval_key in approved:
            return PermissionDecision(
                decision="allow",
                risk_level="HIGH",
                reason="Đã được duyệt chạy script phân tích dữ liệu.",
                approval_key=approval_key,
            )
        return PermissionDecision(
            decision="require_approval",
            risk_level="HIGH",
            reason="Chạy script Python phân tích dữ liệu / vẽ biểu đồ cần người dùng duyệt",
            approval_key=approval_key,
        )

    if tool_name == "delete_file":
        rel_path = _normalize_rel_path(str(args.get("path", "")))
        approval_key = f"delete_file:{rel_path}"
        if approval_key in approved:
            return PermissionDecision(
                decision="allow",
                risk_level="HIGH",
                reason="Đã được duyệt xóa file.",
                approval_key=approval_key,
            )
        return PermissionDecision(
            decision="require_approval",
            risk_level="HIGH",
            reason=f"Xóa file '{rel_path}' cần người dùng xác nhận.",
            approval_key=approval_key,
        )

    if tool_name == "run_shell_command":
        cmd = str(args.get("command", "")).strip()
        d_patterns = DEFAULT_DANGEROUS_PATTERNS if dangerous_patterns is None else dangerous_patterns
        a_patterns = DEFAULT_APPROVAL_REQUIRED_PATTERNS if approval_patterns is None else approval_patterns

        for pat in d_patterns:
            if re.search(pat, cmd, re.IGNORECASE):
                return PermissionDecision(
                    decision="deny",
                    risk_level="HIGH",
                    reason="Lệnh bị chặn vì lý do an toàn hệ thống.",
                )

        for pat, reason in a_patterns:
            if re.search(pat, cmd, re.IGNORECASE):
                approval_key = f"shell:{cmd}"
                if cmd in approved or approval_key in approved:
                    return PermissionDecision(
                        decision="allow",
                        risk_level="HIGH",
                        reason="Lệnh đã được duyệt trước.",
                        approval_key=approval_key,
                    )
                return PermissionDecision(
                    decision="require_approval",
                    risk_level="HIGH",
                    reason=reason,
                    approval_key=approval_key,
                )

        return PermissionDecision(
            decision="allow",
            risk_level="MEDIUM",
            reason="Lệnh shell an toàn.",
        )

    if tool_name == "http_request":
        raw_url = str(args.get("url", "")).strip()
        method = str(args.get("method", "GET")).strip().upper() or "GET"
        if any(ch in raw_url for ch in ("\r", "\n")):
            return PermissionDecision(
                decision="deny",
                risk_level="HIGH",
                reason="URL chứa ký tự không hợp lệ.",
            )
        parsed = urlparse(raw_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return PermissionDecision(
                decision="deny",
                risk_level="HIGH",
                reason="Chỉ hỗ trợ URL http:// hoặc https:// có hostname hợp lệ.",
            )
        if parsed.username is not None or parsed.password is not None:
            return PermissionDecision(
                decision="deny",
                risk_level="HIGH",
                reason="URL không được chứa thông tin đăng nhập (userinfo).",
            )
        try:
            port = parsed.port
        except ValueError:
            return PermissionDecision(
                decision="deny",
                risk_level="HIGH",
                reason="Cổng (port) trong URL không hợp lệ.",
            )

        host = parsed.hostname.lower()
        try:
            crew_port = int(get_env_value("APP_PORT", "8899") or "8899")
        except ValueError:
            crew_port = 8899
        effective_port = port if port is not None else (443 if parsed.scheme == "https" else 80)

        if host in {"localhost", "127.0.0.1", "::1"}:
            if effective_port == crew_port:
                return PermissionDecision(
                    decision="deny",
                    risk_level="HIGH",
                    reason="Chặn tự gọi cổng nội bộ Crew Studio.",
                )
            return PermissionDecision(
                decision="allow",
                risk_level="MEDIUM",
                reason="Cho phép kiểm thử HTTP local ngoài cổng Crew Studio.",
            )

        if _is_blocked_private_or_metadata_host(host):
            return PermissionDecision(
                decision="deny",
                risk_level="HIGH",
                reason=f"Chặn truy cập IP nội bộ/metadata: {host}.",
            )

        payload_digest = _canonical_digest(
            {
                "url": raw_url,
                "headers": args.get("headers") or {},
                "body": args.get("body"),
            }
        )
        approval_key = f"http:{method}:{host}:{effective_port}:{payload_digest}"
        if approval_key in approved:
            return PermissionDecision(
                decision="allow",
                risk_level="HIGH",
                reason="Yêu cầu HTTP đã được duyệt khớp tham số.",
                approval_key=approval_key,
            )
        return PermissionDecision(
            decision="require_approval",
            risk_level="HIGH",
            reason=f"Gửi {method} tới host ngoài '{host}' cần người dùng xác nhận.",
            approval_key=approval_key,
        )

    return PermissionDecision(
        decision="allow",
        risk_level=catalog_risk,
        reason="",
    )


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in val.items():
            key_str = str(k)
            if _SENSITIVE_KEY_RE.search(key_str):
                cleaned[key_str] = "***REDACTED***"
            else:
                cleaned[key_str] = _sanitize_value(v)
        return cleaned
    if isinstance(val, list):
        return [_sanitize_value(item) for item in val]
    if isinstance(val, str):
        if len(val) > 220:
            return val[:220] + "...[truncated]"
        return val
    return val


def redact_arguments(arguments: Dict[str, Any]) -> str:
    sanitized = _sanitize_value(arguments or {})
    try:
        return json.dumps(sanitized, ensure_ascii=False)
    except Exception:
        return "{}"


def record_audit_event(
    *,
    tool_name: str,
    risk_level: str,
    decision: str,
    run_id: str = "",
    task_id: str = "",
    agent_id: str = "",
    agent_name: str = "",
    arguments: Optional[Dict[str, Any]] = None,
    args_redacted: Optional[str] = None,
    result_status: str = "ok",
    detail: str = "",
    duration_ms: int = 0,
) -> Dict[str, Any]:
    from backend import database as db

    redacted = args_redacted if args_redacted is not None else redact_arguments(arguments or {})
    return db.add_audit_log(
        run_id=run_id,
        task_id=task_id,
        agent_id=agent_id,
        agent_name=agent_name,
        tool_name=tool_name,
        risk_level=risk_level,
        decision=decision,
        args_redacted=redacted,
        result_status=result_status,
        detail=detail,
        duration_ms=duration_ms,
    )
