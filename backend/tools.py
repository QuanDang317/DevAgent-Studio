import asyncio
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Coroutine, Dict, List, Optional, Set, Tuple

from backend import database as db
from backend.config import get_workspace_dir
from backend.permission_engine import (
    DEFAULT_ROLE_TOOLS,
    evaluate_tool_permission,
    record_audit_event,
)
from backend.security import build_sanitized_subprocess_env

DANGEROUS_PATTERNS = [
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

APPROVAL_REQUIRED_PATTERNS = [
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

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_MAX_FILE_LOCKS = 2048
_file_locks_guard = threading.Lock()
_file_locks: "OrderedDict[str, threading.Lock]" = OrderedDict()


def _is_symlink_or_junction(p: Path) -> bool:
    return p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())


def _get_file_lock(resolved_path: Path, ws_resolved: Optional[Path] = None) -> threading.Lock:
    if ws_resolved is not None and not resolved_path.is_relative_to(ws_resolved):
        raise ValueError("Đường dẫn vượt ra ngoài thư mục Workspace cho phép.")
    key = str(resolved_path).lower()
    with _file_locks_guard:
        if key in _file_locks:
            _file_locks.move_to_end(key)
            return _file_locks[key]
        if len(_file_locks) >= _MAX_FILE_LOCKS:
            for old_key in list(_file_locks.keys()):
                if len(_file_locks) < _MAX_FILE_LOCKS:
                    break
                if not _file_locks[old_key].locked():
                    _file_locks.pop(old_key, None)
        lock = threading.Lock()
        _file_locks[key] = lock
        return lock


def _effective_workspace(workspace_override: Optional[Path] = None) -> Path:
    return (workspace_override or get_workspace_dir()).resolve()


def _resolve_safe_path(rel_path: str, workspace_override: Optional[Path] = None) -> Path:
    """Strictly contain path inside workspace (or isolated worktree) using Path.is_relative_to()."""
    ws_resolved = _effective_workspace(workspace_override)
    cleaned = rel_path.strip()
    if not cleaned:
        raise ValueError("Đường dẫn file không được để trống.")

    raw_p = Path(cleaned)
    if raw_p.is_absolute():
        raise ValueError("Chỉ chấp nhận đường dẫn tương đối bên trong Workspace.")

    cur = ws_resolved
    for part in raw_p.parts:
        if part in ("", "."):
            continue
        if ":" in part:
            raise ValueError("Đường dẫn chứa ký tự ':' không hợp lệ.")
        base_name = part.split(".")[0].upper()
        if base_name in _WINDOWS_RESERVED_NAMES:
            raise ValueError("Tên file/thư mục trùng tên thiết bị hệ thống.")
        cur = cur / part
        if _is_symlink_or_junction(cur):
            link_target = cur.resolve()
            if not link_target.is_relative_to(ws_resolved):
                raise ValueError("Từ chối symlink/junction trỏ ra ngoài thư mục Workspace.")

    candidate = ws_resolved / cleaned
    target = candidate.resolve()
    if not target.is_relative_to(ws_resolved):
        raise ValueError("Đường dẫn vượt ra ngoài thư mục Workspace cho phép.")
    return target


def check_command_requires_approval(cmd: str) -> Optional[str]:
    for pat, reason in APPROVAL_REQUIRED_PATTERNS:
        if re.search(pat, cmd, re.IGNORECASE):
            return reason
    return None


def _infer_file_type(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    mapping = {
        ".md": "Markdown",
        ".txt": "Text",
        ".py": "Python",
        ".js": "JavaScript",
        ".ts": "TypeScript",
        ".tsx": "React TSX",
        ".jsx": "React JSX",
        ".html": "HTML",
        ".css": "CSS",
        ".json": "JSON",
        ".yaml": "YAML",
        ".yml": "YAML",
        ".csv": "CSV",
        ".sql": "SQL",
        ".sh": "Shell",
        ".ps1": "PowerShell",
    }
    return mapping.get(ext, ext.lstrip(".").upper() or "File")


def list_workspace_tree(workspace_override: Optional[Path] = None) -> List[Dict[str, Any]]:
    ws = _effective_workspace(workspace_override)
    items: List[Dict[str, Any]] = []
    ignore_dirs = {".git", ".crew-worktrees", "node_modules", ".venv", "__pycache__", ".next", "dist"}
    for root, dirs, files in os.walk(ws, followlinks=False):
        dirs[:] = sorted(
            [d for d in dirs if d not in ignore_dirs and not _is_symlink_or_junction(Path(root) / d)]
        )
        rel_root = Path(root).relative_to(ws)
        for fname in sorted(files):
            full = Path(root) / fname
            if _is_symlink_or_junction(full):
                try:
                    if not full.resolve().is_relative_to(ws):
                        continue
                except OSError:
                    continue
            rel = (rel_root / fname).as_posix() if str(rel_root) != "." else fname
            try:
                stat = full.stat()
                size = stat.st_size
                mtime = stat.st_mtime
            except OSError:
                size = 0
                mtime = 0
            items.append(
                {
                    "name": fname,
                    "path": rel,
                    "size_bytes": size,
                    "file_type": _infer_file_type(fname),
                    "updated_at": mtime,
                }
            )
    return items


def read_workspace_file_with_meta(
    rel_path: str, workspace_override: Optional[Path] = None
) -> Tuple[str, float]:
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {rel_path}")
    with _get_file_lock(target, ws):
        content = target.read_text(encoding="utf-8", errors="replace")
        mtime = target.stat().st_mtime
        return content, mtime


def read_workspace_file(rel_path: str, workspace_override: Optional[Path] = None) -> str:
    content, _ = read_workspace_file_with_meta(rel_path, workspace_override=workspace_override)
    return content


def write_workspace_file(
    rel_path: str,
    content: str,
    expected_mtime: Optional[float] = None,
    workspace_override: Optional[Path] = None,
    create_only: bool = False,
) -> Dict[str, Any]:
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    lock = _get_file_lock(target, ws)
    with lock:
        if create_only and target.exists():
            raise FileExistsError(
                f"File '{rel_path}' đã tồn tại. Không thể ghi đè bằng thao tác tạo file mới."
            )
        if expected_mtime is not None:
            if not math.isfinite(expected_mtime):
                raise ValueError("Giá trị expected_mtime không hợp lệ.")
            if target.exists():
                current_mtime = target.stat().st_mtime
                if abs(current_mtime - expected_mtime) > 1e-3:
                    raise FileExistsError(
                        f"Xung đột phiên bản: file '{rel_path}' vừa bị thay đổi bởi tác vụ khác."
                    )

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".crew_tmp_", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmpf:
                tmpf.write(content)
            for attempt in range(3):
                try:
                    os.replace(tmp_name, target)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        rel = target.relative_to(ws).as_posix()
        stat = target.stat()
        return {
            "filename": target.name,
            "path": rel,
            "size_bytes": stat.st_size,
            "file_type": _infer_file_type(target.name),
            "updated_at": stat.st_mtime,
        }


def delete_workspace_file(rel_path: str, workspace_override: Optional[Path] = None) -> bool:
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    with _get_file_lock(target, ws):
        if target.exists() and target.is_file():
            target.unlink()
            return True
        return False


async def kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if os.name == "nt":
        try:
            res = await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=2,
            )
            if res.returncode != 0:
                try:
                    proc.kill()
                except Exception:
                    pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    else:
        try:
            proc.kill()
        except Exception:
            pass
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=1.5)
        except Exception:
            pass


async def run_shell_in_dir(cmd: str, cwd: Path) -> Dict[str, Any]:
    for pat in DANGEROUS_PATTERNS:
        if re.search(pat, cmd, re.IGNORECASE):
            return {"ok": False, "error": "Lệnh bị chặn vĩnh viễn vì lý do an toàn hệ thống."}
    proc = await asyncio.create_subprocess_shell(
        cmd,
        cwd=str(cwd),
        env=build_sanitized_subprocess_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=25.0)
    except asyncio.TimeoutError:
        await kill_process_tree(proc)
        return {"ok": False, "error": "Lệnh vượt quá 25 giây và đã tự dừng."}
    except asyncio.CancelledError:
        await kill_process_tree(proc)
        raise
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": stdout.decode("utf-8", errors="replace")[:4000],
        "stderr": stderr.decode("utf-8", errors="replace")[:2000],
    }


AGENT_TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "Liệt kê tất cả các file đang có trong Workspace/Worktree hiện tại của Run.",
        "parameters": {
            "type": "object",
            "properties": {
                "subdir": {
                    "type": "string",
                    "description": "Thư mục con muốn lọc (để trống để liệt kê toàn bộ).",
                }
            },
            "required": [],
        },
    },
    {
        "name": "read_file",
        "description": "Đọc nội dung một file trong Workspace/Worktree hiện tại.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Đường dẫn tương đối của file.",
                }
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": (
            "Tạo mới hoặc cập nhật file tài liệu (.md) hoặc mã nguồn. "
            "File sau khi tạo sẽ tự động hiện thành thẻ đính kèm và xuất hiện trong Diff Review nếu chạy Worktree."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Đường dẫn tương đối trong Workspace, ví dụ: docs/plan.md hoặc src/app.py",
                },
                "content": {
                    "type": "string",
                    "description": "Toàn bộ nội dung chi tiết của file.",
                },
                "summary": {
                    "type": "string",
                    "description": "Mô tả ngắn 1 câu về nội dung file.",
                },
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "create_task",
        "description": "Tạo thẻ công việc trên bảng Kanban.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Tiêu đề ngắn gọn của task."},
                "description": {"type": "string", "description": "Mô tả chi tiết."},
                "assigned_to": {
                    "type": "string",
                    "description": "ID hoặc tên agent phụ trách.",
                },
                "status": {
                    "type": "string",
                    "enum": ["todo", "working", "needs_you", "in_review", "done"],
                    "description": "Trạng thái task.",
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high"],
                },
            },
            "required": ["title"],
        },
    },
    {
        "name": "ask_human",
        "description": (
            "Tạm dừng Run để hỏi người dùng khi cần quyết định quan trọng hoặc thiếu thông tin. "
            "Nên kèm 2–4 lựa chọn ngắn gọn trong `options` để người dùng bấm chọn 1 click."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "Câu hỏi rõ ràng, cụ thể gửi người dùng.",
                },
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Danh sách 2–4 lựa chọn đề xuất để người dùng bấm chọn nhanh.",
                },
            },
            "required": ["question"],
        },
    },
    {
        "name": "run_shell_command",
        "description": (
            "Chạy lệnh shell trong Workspace/Worktree (ví dụ: python test.py, npm test, git status). "
            "Các lệnh nhạy cảm (cài gói, xóa file, git push) sẽ tự động chuyển sang chờ người dùng duyệt."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Câu lệnh cần thực thi.",
                }
            },
            "required": ["command"],
        },
    },
    {
        "name": "ask_teammate",
        "description": "Hỏi trực tiếp một đồng đội AI khác trong team và nhận câu trả lời ngay.",
        "parameters": {
            "type": "object",
            "properties": {
                "teammate_name": {"type": "string", "description": "Tên hoặc ID đồng đội muốn hỏi."},
                "question": {"type": "string", "description": "Câu hỏi cụ thể gửi cho đồng đội."},
            },
            "required": ["teammate_name", "question"],
        },
    },
    {
        "name": "read_file_lines",
        "description": "Đọc một khoảng dòng cụ thể trong file Workspace kèm SHA-256 version.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối của file."},
                "start_line": {"type": "integer", "description": "Dòng bắt đầu (mặc định 1)."},
                "end_line": {"type": "integer", "description": "Dòng kết thúc (mặc định 200, tối đa 400 dòng/lần)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Chỉnh sửa chính xác một đoạn nội dung duy nhất trong file Workspace "
            "(thay thế `old_text` bằng `new_text`, kiểm tra SHA-256 tránh ghi đè xung đột)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối của file cần sửa."},
                "old_text": {"type": "string", "description": "Đoạn văn bản gốc khớp chính xác 1 vị trí trong file."},
                "new_text": {"type": "string", "description": "Đoạn văn bản mới thay thế."},
                "expected_sha256": {"type": "string", "description": "Mã SHA-256 kỳ vọng của file (tùy chọn)."},
                "summary": {"type": "string", "description": "Mô tả ngắn 1 câu về thay đổi."},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "delete_file",
        "description": "Xóa một file trong Workspace (luôn yêu cầu người dùng phê duyệt trước).",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối của file cần xóa."},
                "reason": {"type": "string", "description": "Lý do xóa file."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "grep_search",
        "description": "Tìm kiếm chuỗi hoặc regex trong các file text của Workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Chuỗi hoặc biểu thức regex cần tìm."},
                "subdir": {"type": "string", "description": "Thư mục con hoặc file cụ thể muốn giới hạn tìm kiếm."},
                "file_glob": {"type": "string", "description": "Mẫu tên file, ví dụ *.py hoặc *.tsx."},
                "max_results": {"type": "integer", "description": "Số kết quả tối đa (mặc định 80)."},
                "case_sensitive": {"type": "boolean", "description": "Phân biệt hoa/thường hay không."},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "inspect_sqlite",
        "description": "Kiểm tra schema hoặc chạy câu lệnh SQL đọc-only (SELECT/WITH/PRAGMA table_info/EXPLAIN) trên file SQLite.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối tới file .db/.sqlite trong Workspace."},
                "sql_query": {"type": "string", "description": "Câu truy vấn SQL đọc-only (để trống để liệt kê bảng và schema)."},
                "max_rows": {"type": "integer", "description": "Số dòng tối đa trả về (mặc định 100)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "http_request",
        "description": "Gửi HTTP request an toàn (chặn IP nội bộ/metadata) tới endpoint local hoặc host ngoài được duyệt.",
        "parameters": {
            "type": "object",
            "properties": {
                "method": {
                    "type": "string",
                    "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
                    "description": "Phương thức HTTP.",
                },
                "url": {"type": "string", "description": "URL đầy đủ (http:// hoặc https://)."},
                "headers": {"type": "object", "description": "HTTP headers dạng key-value (tùy chọn)."},
                "body": {"type": "string", "description": "Nội dung request body (tùy chọn)."},
            },
            "required": ["method", "url"],
        },
    },
    {
        "name": "run_tests",
        "description": "Tự động phát hiện và chạy bộ kiểm thử (unittest/pytest/tsc/npm test) trong Workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "command_id": {"type": "string", "description": "ID bộ test cụ thể (tùy chọn, vd python-unittest, python-pytest)."},
                "custom_target": {"type": "string", "description": "Đường dẫn tương đối tới file/thư mục test cụ thể (tùy chọn)."},
            },
            "required": [],
        },
    },
    {
        "name": "project_memory_read",
        "description": "Đọc bộ nhớ dài hạn (Project Memory) của Workspace hiện tại.",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["profile", "architecture", "completed_task", "known_issue", "code_ref"],
                    "description": "Lọc theo phân loại memory (tùy chọn).",
                },
            },
            "required": [],
        },
    },
    {
        "name": "project_memory_write",
        "description": "Ghi chú kiến trúc, lỗi đã biết hoặc thông tin dự án vào Project Memory (ở trạng thái draft).",
        "parameters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["profile", "architecture", "completed_task", "known_issue", "code_ref"],
                    "description": "Phân loại mục nhớ.",
                },
                "mem_key": {"type": "string", "description": "Khóa định danh ngắn (slug), ví dụ auth-flow."},
                "title": {"type": "string", "description": "Tiêu đề ngắn gọn."},
                "content": {"type": "string", "description": "Nội dung chi tiết cần ghi nhớ."},
                "source_ref": {"type": "string", "description": "File nguồn liên quan trong Workspace để theo dõi freshness (tùy chọn)."},
            },
            "required": ["category", "mem_key", "title", "content"],
        },
    },
    {
        "name": "read_document",
        "description": "Đọc và trích xuất nội dung có cấu trúc kèm locator từ tài liệu PDF, Word (.docx), Excel (.xlsx), Markdown hoặc mã nguồn.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối tới tài liệu trong Workspace."},
                "page_or_range": {"type": "string", "description": "Trang PDF (vd '1-3'), sheet/dòng Excel (vd 'Sheet1:R1-40'), hoặc chỉ số phần (tùy chọn)."},
                "max_chars": {"type": "integer", "description": "Số ký tự tối đa trả về (mặc định 15000)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "export_docx_report",
        "description": "Xuất nội dung Markdown (heading, bảng, danh sách, code block) ra file báo cáo Word (.docx) trong Workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối file .docx muốn xuất, ví dụ: reports/summary.docx"},
                "title": {"type": "string", "description": "Tiêu đề chính của báo cáo Word."},
                "markdown_content": {"type": "string", "description": "Nội dung báo cáo định dạng Markdown."},
            },
            "required": ["path", "title", "markdown_content"],
        },
    },
    {
        "name": "search_knowledge",
        "description": "Tìm kiếm tri thức trong codebase và tài liệu Workspace bằng Hybrid RAG (FTS5 BM25 + Embedding Vector).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Câu hỏi hoặc từ khóa cần tìm."},
                "top_k": {"type": "integer", "description": "Số đoạn bằng chứng tối đa trả về (mặc định 6)."},
                "file_filter": {"type": "string", "description": "Lọc theo phần đường dẫn file (tùy chọn)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "profile_dataset",
        "description": "Soi schema, kiểu dữ liệu, tỷ lệ null, min/max/mean/median, top values và dòng mẫu của file CSV/TSV/Excel/Parquet/JSON.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Đường dẫn tương đối tới file dữ liệu trong Workspace."},
                "sample_rows": {"type": "integer", "description": "Số dòng mẫu hiển thị (1-10, mặc định 5)."},
                "sheet_name": {"type": "string", "description": "Tên sheet nếu là file Excel (mặc định sheet đầu tiên)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "query_dataset_sql",
        "description": "Chạy câu lệnh DuckDB SQL chỉ-đọc (SELECT/WITH/DESCRIBE/SUMMARIZE) trên dataset (bảng `data`) và tùy chọn xuất kết quả ra CSV/XLSX/Parquet/JSON.",
        "parameters": {
            "type": "object",
            "properties": {
                "sql_query": {"type": "string", "description": "Câu truy vấn SQL đọc-only (truy vấn bảng `data`)."},
                "dataset_path": {"type": "string", "description": "Đường dẫn tương đối file dataset để nạp vào bảng `data` (tùy chọn)."},
                "sheet_name": {"type": "string", "description": "Tên sheet nếu dataset là Excel (tùy chọn)."},
                "export_rel_path": {"type": "string", "description": "Đường dẫn tương đối xuất kết quả (.csv/.xlsx/.parquet/.json, tùy chọn)."},
                "max_rows": {"type": "integer", "description": "Số dòng hiển thị tối đa (1-500, mặc định 100)."},
            },
            "required": ["sql_query"],
        },
    },
    {
        "name": "run_data_script",
        "description": "Chạy script Python (.py) phân tích dữ liệu / vẽ biểu đồ trong Workspace (cần người dùng duyệt) và thu thập các file ảnh/dữ liệu sinh ra.",
        "parameters": {
            "type": "object",
            "properties": {
                "script_path": {"type": "string", "description": "Đường dẫn tương đối tới file .py trong Workspace."},
                "timeout": {"type": "number", "description": "Thời gian chạy tối đa bằng giây (5-120, mặc định 90)."},
            },
            "required": ["script_path"],
        },
    },
    {
        "name": "transform_image",
        "description": "Xử lý ảnh cục bộ bằng Pillow (resize, crop, convert, thumbnail, watermark, grid) và lưu vào Workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "input_path": {"type": "string", "description": "Đường dẫn tương đối tới ảnh nguồn trong Workspace."},
                "output_path": {"type": "string", "description": "Đường dẫn tương đối file ảnh đầu ra (.png/.jpg/.webp/.bmp)."},
                "action": {
                    "type": "string",
                    "enum": ["resize", "crop", "convert", "thumbnail", "watermark", "grid"],
                    "description": "Loại thao tác xử lý ảnh.",
                },
                "params": {"type": "object", "description": "Tham số tùy chọn theo action (width, height, quality, text, position, cols, extra_inputs...)."},
            },
            "required": ["input_path", "output_path", "action"],
        },
    },
    {
        "name": "generate_image",
        "description": "Tạo hoặc chỉnh sửa ảnh minh họa bằng Gemini (Nano Banana 2.1) và lưu vào Workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Mô tả chi tiết bức ảnh cần tạo hoặc chỉnh sửa."},
                "output_path": {"type": "string", "description": "Đường dẫn tương đối lưu ảnh (mặc định assets/generated.png)."},
                "aspect_ratio": {
                    "type": "string",
                    "enum": ["1:1", "16:9", "9:16", "4:3", "3:4"],
                    "description": "Tỷ lệ khung hình của ảnh (mặc định 16:9).",
                },
                "reference_image_path": {"type": "string", "description": "Đường dẫn tương đối tới ảnh tham chiếu (tùy chọn)."},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "generate_speech_tts",
        "description": "Tạo tệp âm thanh giọng đọc (.wav) từ văn bản bằng Gemini 3.8 TTS.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Nội dung văn bản cần chuyển thành giọng đọc."},
                "output_path": {"type": "string", "description": "Đường dẫn tương đối lưu file âm thanh .wav (mặc định assets/voiceover.wav)."},
                "voice": {"type": "string", "description": "Tên giọng đọc (mặc định Kore)."},
                "style": {"type": "string", "description": "Phong cách/ngữ điệu đọc (mặc định 'clear, natural narration')."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "process_media_ffmpeg",
        "description": "Xử lý Video/Audio bằng FFmpeg (trim, compress, extract_audio, burn_subtitles, slideshow). Luôn yêu cầu người dùng duyệt trước.",
        "parameters": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["trim", "compress", "extract_audio", "burn_subtitles", "slideshow"],
                    "description": "Thao tác FFmpeg cần thực hiện.",
                },
                "input_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Danh sách đường dẫn tương đối tới các file đầu vào.",
                },
                "output_path": {"type": "string", "description": "Đường dẫn tương đối tới file đầu ra."},
                "options": {"type": "object", "description": "Tùy chọn theo operation (start_sec, duration_sec, crf, preset, max_width, seconds_per_slide)."},
            },
            "required": ["operation", "input_files", "output_path"],
        },
    },
]


def get_gemini_tools(allowed_tools: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    specs = (
        AGENT_TOOLS_SPEC
        if allowed_tools is None
        else [t for t in AGENT_TOOLS_SPEC if t["name"] in allowed_tools]
    )
    return [
        {
            "type": "function",
            "name": t["name"],
            "description": t["description"],
            "parameters": t["parameters"],
        }
        for t in specs
    ]


def get_openai_tools(allowed_tools: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    specs = (
        AGENT_TOOLS_SPEC
        if allowed_tools is None
        else [t for t in AGENT_TOOLS_SPEC if t["name"] in allowed_tools]
    )
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in specs
    ]


class ToolExecutionContext:
    def __init__(
        self,
        agent: Dict[str, Any],
        channel_id: str,
        job_id: Optional[str] = None,
        workspace_override: Optional[Path] = None,
        approved_commands: Optional[Set[str]] = None,
        task_contract: Optional[Dict[str, Any]] = None,
        approved_actions: Optional[Set[str]] = None,
        ask_teammate_cb: Optional[Callable[[str, str, Dict[str, Any]], Coroutine[Any, Any, str]]] = None,
        on_status_cb: Optional[Callable[[str], Coroutine[Any, Any, None]]] = None,
        on_task_cb: Optional[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = None,
        on_files_cb: Optional[Callable[[], Coroutine[Any, Any, None]]] = None,
        on_run_cb: Optional[Callable[[Dict[str, Any]], Coroutine[Any, Any, None]]] = None,
        is_cancelled_cb: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.agent = agent
        self.channel_id = channel_id
        self.job_id = job_id
        self.workspace_override = workspace_override
        self._source_approved_actions = approved_actions
        self._source_approved_commands = approved_commands
        merged_approved: Set[str] = set(approved_commands or set())
        if approved_actions:
            merged_approved.update(approved_actions)
        self.approved_actions: Set[str] = merged_approved
        self.approved_commands: Set[str] = merged_approved
        self.task_contract: Optional[Dict[str, Any]] = task_contract
        self.ask_teammate_cb = ask_teammate_cb
        self.on_status_cb = on_status_cb
        self.on_task_cb = on_task_cb
        self.on_files_cb = on_files_cb
        self.on_run_cb = on_run_cb
        self.is_cancelled_cb = is_cancelled_cb
        self.created_artifacts: List[Dict[str, Any]] = []
        self.tool_call_logs: List[Dict[str, Any]] = []
        self.read_mtimes: Dict[str, float] = {}
        self.read_sha256s: Dict[str, str] = {}
        self.tool_calls_count: int = 0
        self.waiting_human_question: Optional[str] = None

    def _effective_agent_for_permission(self) -> Dict[str, Any]:
        if self.agent.get("role") or self.agent.get("allowed_tools"):
            return self.agent
        ag_id = str(self.agent.get("id", "")).lower()
        if ag_id in DEFAULT_ROLE_TOOLS:
            return {**self.agent, "role": ag_id}
        return self.agent

    def _check_not_paused_or_cancelled(self) -> None:
        if self.is_cancelled_cb and self.is_cancelled_cb():
            raise asyncio.CancelledError("Tác vụ đã bị dừng.")
        if db.get_all_settings().get("paused"):
            raise asyncio.CancelledError("Hệ thống đang tạm dừng (Paused).")

    async def _log_step(self, step_type: str, title: str, detail: str = "", status: str = "ok") -> None:
        if not self.job_id:
            return
        db.add_job_step(
            job_id=self.job_id,
            step_type=step_type,
            title=title,
            detail=detail,
            agent_id=self.agent["id"],
            agent_name=self.agent["name"],
            status=status,
        )
        if self.on_run_cb:
            run_data = db.get_run_with_steps(self.job_id)
            if run_data:
                await self.on_run_cb(run_data)

    def _norm_rel_key(self, rel_path: str) -> str:
        ws = _effective_workspace(self.workspace_override)
        return _resolve_safe_path(rel_path, ws).relative_to(ws).as_posix()

    def _build_approval_question(self, name: str, args: Dict[str, Any], reason: str) -> str:
        if name == "run_shell_command":
            cmd = str(args.get("command", "")).strip()
            return f"Cho phép chạy lệnh `{cmd}`? ({reason})"
        if name == "delete_file":
            return f"Cho phép xóa file `{args.get('path', '')}`? ({reason})"
        if name == "run_data_script":
            return f"Cho phép chạy script phân tích dữ liệu `{args.get('script_path') or args.get('path', '')}`? ({reason})"
        if name == "process_media_ffmpeg":
            op = str(args.get("operation", "")).strip()
            out = str(args.get("output_path", "")).strip()
            return f"Cho phép xử lý Video/Audio bằng FFmpeg (`{op}` -> `{out}`)? ({reason})"
        if name == "http_request":
            method = str(args.get("method", "GET")).upper()
            url = str(args.get("url", ""))
            return f"Cho phép gửi `{method}` tới `{url}`? ({reason})"
        return f"Cho phép thực thi tool `{name}`? ({reason})"

    async def execute(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        self._check_not_paused_or_cancelled()
        args = arguments or {}
        self.tool_call_logs.append(
            {
                "tool": name,
                "args": {
                    k: (str(v)[:140] + "..." if len(str(v)) > 140 else v)
                    for k, v in args.items()
                },
            }
        )

        t0 = time.perf_counter()
        task_id = str((self.task_contract or {}).get("task_id", ""))
        agent_id = str(self.agent.get("id", ""))
        agent_name = str(self.agent.get("name", ""))
        perm = evaluate_tool_permission(
            agent=self._effective_agent_for_permission(),
            tool_name=name,
            arguments=args,
            task_contract=self.task_contract,
            tool_calls_used=self.tool_calls_count,
            approved_actions=self.approved_actions,
            dangerous_patterns=DANGEROUS_PATTERNS,
            approval_patterns=APPROVAL_REQUIRED_PATTERNS,
            workspace_override=_effective_workspace(self.workspace_override),
        )

        if perm.decision == "deny":
            duration_ms = int((time.perf_counter() - t0) * 1000)
            record_audit_event(
                tool_name=name,
                risk_level=perm.risk_level,
                decision=perm.decision,
                run_id=self.job_id or "",
                task_id=task_id,
                agent_id=agent_id,
                agent_name=agent_name,
                arguments=args,
                result_status="denied",
                detail=perm.reason,
                duration_ms=duration_ms,
            )
            await self._log_step("tool", f"Từ chối tool {name}", perm.reason, status="rejected")
            return {"ok": False, "status": "denied", "error": perm.reason}

        if perm.decision == "require_approval":
            pending_type = "shell" if name == "run_shell_command" else "tool_approval"
            question = self._build_approval_question(name, args, perm.reason)
            self.waiting_human_question = question
            if self.job_id:
                db.update_job(
                    self.job_id,
                    status="waiting_human",
                    stage="waiting_approval",
                    current_agent_id=agent_id,
                    question=question,
                    options=["Duyệt thao tác", "Từ chối"],
                    pending_action={
                        "type": pending_type,
                        "tool_name": name,
                        "approval_key": perm.approval_key,
                        "agent_id": agent_id,
                        "workspace_path": str(_effective_workspace(self.workspace_override)),
                        "command": str(args.get("command", "")),
                        "arguments": args,
                        "reason": perm.reason,
                    },
                )
            duration_ms = int((time.perf_counter() - t0) * 1000)
            record_audit_event(
                tool_name=name,
                risk_level=perm.risk_level,
                decision=perm.decision,
                run_id=self.job_id or "",
                task_id=task_id,
                agent_id=agent_id,
                agent_name=agent_name,
                arguments=args,
                result_status="waiting_approval",
                detail=perm.reason,
                duration_ms=duration_ms,
            )
            target_label = str(
                args.get("command")
                or args.get("script_path")
                or args.get("output_path")
                or args.get("path")
                or args.get("url")
                or name
            )[:60]
            await self._log_step(
                "approval_request",
                f"Xin duyệt {name}: {target_label}",
                perm.reason,
                status="waiting",
            )
            task = db.create_task(
                title=f"Duyệt {name}: {target_label[:45]}",
                description=f"{perm.reason}\nTool: `{name}`",
                status="needs_you",
                assigned_agent_id=agent_id,
                priority="high",
                created_by=agent_id,
            )
            if self.on_task_cb:
                await self.on_task_cb(task)
            return {
                "ok": False,
                "status": "waiting_approval",
                "approval_key": perm.approval_key,
                "message": f"Thao tác `{name}` cần người dùng bấm Duyệt trong Run Center hoặc khung Chat trước khi chạy. Hãy dừng lại chờ người dùng duyệt.",
            }

        # One-time consumption of an approved high-risk action key so it cannot be replayed silently
        cmd_clean = str(args.get("command", "")).strip() if name == "run_shell_command" else ""
        if perm.approval_key and (
            perm.approval_key in self.approved_actions
            or (cmd_clean and cmd_clean in self.approved_actions)
        ):
            self.approved_actions.discard(perm.approval_key)
            if self._source_approved_actions is not None:
                self._source_approved_actions.discard(perm.approval_key)
            if self._source_approved_commands is not None:
                self._source_approved_commands.discard(perm.approval_key)
            if cmd_clean:
                self.approved_actions.discard(cmd_clean)
                self.approved_commands.discard(cmd_clean)
                if self._source_approved_actions is not None:
                    self._source_approved_actions.discard(cmd_clean)
                if self._source_approved_commands is not None:
                    self._source_approved_commands.discard(cmd_clean)

        self.tool_calls_count += 1
        try:
            res = await self._execute_allowed(name, args)
            duration_ms = int((time.perf_counter() - t0) * 1000)
            record_audit_event(
                tool_name=name,
                risk_level=perm.risk_level,
                decision=perm.decision,
                run_id=self.job_id or "",
                task_id=task_id,
                agent_id=agent_id,
                agent_name=agent_name,
                arguments=args,
                result_status="ok" if res.get("ok", True) else "error",
                detail=str(res.get("error") or res.get("summary") or "")[:300],
                duration_ms=duration_ms,
            )
            return res
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            duration_ms = int((time.perf_counter() - t0) * 1000)
            record_audit_event(
                tool_name=name,
                risk_level=perm.risk_level,
                decision=perm.decision,
                run_id=self.job_id or "",
                task_id=task_id,
                agent_id=agent_id,
                agent_name=agent_name,
                arguments=args,
                result_status="error",
                detail=str(exc)[:300],
                duration_ms=duration_ms,
            )
            await self._log_step("error", f"Lỗi tool {name}", str(exc)[:300], status="error")
            return {"ok": False, "error": str(exc)}

    async def _execute_allowed(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        from backend.code_tools import (
            compute_file_sha256,
            edit_workspace_file_checked,
            grep_workspace,
            inspect_sqlite_readonly,
            read_workspace_lines,
            safe_http_request,
        )
        from backend.data_tools import profile_dataset, query_dataset_sql, run_data_script
        from backend.doc_parser import export_docx_report, read_document_tool
        from backend.media_tools import (
            generate_image,
            generate_speech_tts,
            process_media_ffmpeg,
            transform_image,
        )
        from backend.project_memory import record_memory, verify_workspace_memory
        from backend.rag_service import search_knowledge
        from backend.test_runner import run_project_tests

        if name == "list_files":
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang xem danh sách file...")
            subdir = str(args.get("subdir", "")).strip().strip("/\\")
            files = await asyncio.to_thread(list_workspace_tree, self.workspace_override)
            if subdir:
                files = [f for f in files if f["path"].startswith(subdir)]
            return {"ok": True, "files": files[:100]}

        if name == "read_file":
            path = str(args.get("path", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang đọc {path}...")
            target = _resolve_safe_path(path, self.workspace_override)
            rel_key = self._norm_rel_key(path)
            content = await asyncio.to_thread(read_workspace_file, path, self.workspace_override)
            sha256 = ""
            if target.exists():
                self.read_mtimes[rel_key] = target.stat().st_mtime
                sha256 = await asyncio.to_thread(compute_file_sha256, target)
                self.read_sha256s[rel_key] = sha256
            if len(content) > 15000:
                content = content[:15000] + "\n... [file đã được cắt bớt vì quá dài]"
            await self._log_step("tool", f"Đọc file {rel_key}")
            return {"ok": True, "path": rel_key, "sha256": sha256, "content": content}

        if name == "read_file_lines":
            path = str(args.get("path", ""))
            start_line = int(args.get("start_line", 1) or 1)
            end_line = int(args.get("end_line", 200) or 200)
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang đọc dòng {start_line}-{end_line} của {path}...")
            res = await asyncio.to_thread(
                read_workspace_lines, path, start_line, end_line, self.workspace_override
            )
            rel_key = res["path"]
            self.read_sha256s[rel_key] = res["sha256"]
            target = _resolve_safe_path(path, self.workspace_override)
            if target.exists():
                self.read_mtimes[rel_key] = target.stat().st_mtime
            await self._log_step("tool", f"Đọc dòng {res['line_range']} của {rel_key}")
            return res

        if name == "write_file":
            path = str(args.get("path", ""))
            content = str(args.get("content", ""))
            summary = str(args.get("summary", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang ghi {path}...")
            rel_key = self._norm_rel_key(path)
            expected_mtime = self.read_mtimes.get(rel_key)
            meta = await asyncio.to_thread(
                write_workspace_file, path, content, expected_mtime, self.workspace_override
            )
            self.read_mtimes[rel_key] = meta["updated_at"]
            target = _resolve_safe_path(path, self.workspace_override)
            if target.exists():
                self.read_sha256s[rel_key] = await asyncio.to_thread(compute_file_sha256, target)
            meta["summary"] = summary
            self.created_artifacts.append(meta)
            await self._log_step("tool", f"Ghi file {meta['path']}", summary or f"{meta['size_bytes']} bytes")
            if self.on_files_cb:
                await self.on_files_cb()
            return {"ok": True, "artifact": meta}

        if name == "edit_file":
            path = str(args.get("path", ""))
            old_text = str(args.get("old_text", ""))
            new_text = str(args.get("new_text", ""))
            summary = str(args.get("summary", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang sửa {path}...")
            rel_key = self._norm_rel_key(path)
            expected_sha = str(args.get("expected_sha256") or self.read_sha256s.get(rel_key, ""))
            res = await asyncio.to_thread(
                edit_workspace_file_checked,
                path,
                old_text,
                new_text,
                expected_sha,
                self.workspace_override,
            )
            artifact = res["artifact"]
            self.read_sha256s[rel_key] = res["sha256"]
            self.read_mtimes[rel_key] = artifact["updated_at"]
            artifact["summary"] = summary
            self.created_artifacts.append(artifact)
            diff_preview = (res.get("diff") or "")[:1200]
            detail = (f"{summary}\n{diff_preview}".strip()) if summary else diff_preview
            await self._log_step("tool", f"Sửa file {artifact['path']}", detail)
            if self.on_files_cb:
                await self.on_files_cb()
            return res

        if name == "delete_file":
            path = str(args.get("path", ""))
            reason = str(args.get("reason", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang xóa {path}...")
            rel_key = self._norm_rel_key(path)
            deleted = await asyncio.to_thread(delete_workspace_file, path, self.workspace_override)
            self.read_sha256s.pop(rel_key, None)
            self.read_mtimes.pop(rel_key, None)
            await self._log_step(
                "tool",
                f"Xóa file {rel_key}" if deleted else f"Không tìm thấy file: {rel_key}",
                reason,
                status="ok" if deleted else "error",
            )
            if deleted and self.on_files_cb:
                await self.on_files_cb()
            if not deleted:
                return {"ok": False, "path": rel_key, "deleted": False, "error": f"Không tìm thấy file: {rel_key}"}
            return {"ok": True, "path": rel_key, "deleted": True}

        if name == "grep_search":
            pattern = str(args.get("pattern", ""))
            subdir = str(args.get("subdir", ""))
            file_glob = str(args.get("file_glob", ""))
            max_results = int(args.get("max_results", 80) or 80)
            case_sensitive = bool(args.get("case_sensitive", False))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang tìm '{pattern[:30]}'...")
            res = await asyncio.to_thread(
                grep_workspace,
                pattern,
                subdir,
                file_glob,
                max_results,
                case_sensitive,
                self.workspace_override,
            )
            await self._log_step("tool", f"Tìm kiếm '{pattern[:40]}'", f"{res.get('total_matches', 0)} kết quả")
            return res

        if name == "inspect_sqlite":
            path = str(args.get("path", ""))
            sql_query = str(args.get("sql_query", ""))
            max_rows = int(args.get("max_rows", 100) or 100)
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang soi SQLite {path}...")
            res = await asyncio.to_thread(
                inspect_sqlite_readonly, path, sql_query, max_rows, self.workspace_override
            )
            await self._log_step(
                "tool",
                f"Soi SQLite {res['path']}",
                sql_query[:200] if sql_query else f"{res.get('total_tables', 0)} bảng",
            )
            return res

        if name == "http_request":
            method = str(args.get("method", "GET"))
            url = str(args.get("url", ""))
            headers = args.get("headers") if isinstance(args.get("headers"), dict) else None
            body = args.get("body")
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang gọi {method.upper()} {url[:40]}...")
            res = await safe_http_request(method, url, headers=headers, body=body)
            await self._log_step(
                "tool",
                f"HTTP {method.upper()} {url[:50]}",
                f"Status: {res.get('status_code')}",
                status="ok" if res.get("ok") else "error",
            )
            return res

        if name == "run_tests":
            ws = _effective_workspace(self.workspace_override)
            command_id = args.get("command_id")
            custom_target = str(args.get("custom_target", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang chạy kiểm thử...")
            result = await run_project_tests(
                ws,
                command_id=str(command_id) if command_id else None,
                custom_target=custom_target,
                progress_cb=self.on_status_cb,
            )
            if self.job_id:
                db.update_job(self.job_id, test_summary=result)
            await self._log_step(
                "test",
                f"Chạy test ({result.get('command_id', 'auto')})",
                result.get("summary") or result.get("error", ""),
                status="ok" if result.get("ok") else "error",
            )
            return result

        if name == "project_memory_read":
            ws = _effective_workspace(self.workspace_override)
            res = await asyncio.to_thread(verify_workspace_memory, ws)
            items = res.get("items", [])
            category = str(args.get("category", "")).strip()
            if category:
                items = [it for it in items if it.get("category") == category]
            await self._log_step("tool", "Đọc Project Memory", f"{len(items)} mục")
            return {
                "ok": True,
                "workspace": str(ws),
                "items": items,
                "checked": res.get("checked", 0),
                "marked_stale": res.get("marked_stale", 0),
            }

        if name == "project_memory_write":
            ws = _effective_workspace(self.workspace_override)
            category = str(args.get("category", "architecture")).strip()
            valid_categories = {"profile", "architecture", "completed_task", "known_issue", "code_ref"}
            if category not in valid_categories:
                raise ValueError(f"Category không hợp lệ: {category}")
            mem_key = str(args.get("mem_key", "")).strip()
            title = str(args.get("title", "")).strip()
            content = str(args.get("content", "")).strip()
            if not mem_key or not title or not content:
                raise ValueError("mem_key, title và content không được để trống.")
            source_ref = str(args.get("source_ref", "")).strip()
            item = await asyncio.to_thread(
                record_memory,
                ws,
                category,
                mem_key,
                title,
                content,
                source_ref=source_ref,
                status="draft",
                created_by=self.agent["id"],
            )
            await self._log_step("tool", f"Ghi Project Memory: {title[:50]}", f"[{category}/{mem_key}] (draft)")
            return {"ok": True, "item": item}

        if name == "create_task":
            title = str(args.get("title", "Công việc mới"))
            description = str(args.get("description", ""))
            assigned_raw = str(args.get("assigned_to", "")).strip().lower()
            status = str(args.get("status", "todo"))
            priority = str(args.get("priority", "medium"))
            if status not in {"todo", "working", "needs_you", "in_review", "done"}:
                status = "todo"
            assigned_id = None
            if assigned_raw:
                for ag in db.list_agents():
                    if ag["id"].lower() == assigned_raw or ag["name"].lower() == assigned_raw:
                        assigned_id = ag["id"]
                        break
            task = db.create_task(
                title=title,
                description=description,
                status=status,
                assigned_agent_id=assigned_id,
                priority=priority,
                created_by=self.agent["id"],
            )
            await self._log_step("tool", f"Tạo task: {title}", f"Trạng thái: {status}")
            if self.on_task_cb:
                await self.on_task_cb(task)
            return {"ok": True, "task": task}

        if name == "ask_human":
            question = str(args.get("question", "")).strip() or "Cần xác nhận từ bạn để tiếp tục."
            raw_opts = args.get("options") or []
            options = [str(o).strip() for o in raw_opts if str(o).strip()][:5]
            self.waiting_human_question = question
            if self.job_id:
                db.update_job(
                    self.job_id,
                    status="waiting_human",
                    stage="waiting_approval",
                    current_agent_id=self.agent["id"],
                    question=question,
                    options=options,
                    pending_action={"type": "question", "question": question, "options": options},
                )
            await self._log_step(
                "approval_request",
                "Đang chờ người dùng quyết định",
                question + (f"\nLựa chọn: {', '.join(options)}" if options else ""),
                status="waiting",
            )
            task = db.create_task(
                title=f"Chờ duyệt: {question[:55]}",
                description=question,
                status="needs_you",
                assigned_agent_id=self.agent["id"],
                priority="high",
                created_by=self.agent["id"],
            )
            if self.on_task_cb:
                await self.on_task_cb(task)
            return {
                "ok": True,
                "status": "waiting_human",
                "job_id": self.job_id,
                "options": options,
                "message": "Đã chuyển Run sang trạng thái Chờ duyệt. Hãy tóm tắt câu hỏi và các lựa chọn cho người dùng rồi dừng chờ.",
            }

        if name == "run_shell_command":
            cmd = str(args.get("command", "")).strip()
            if not cmd:
                return {"ok": False, "error": "Lệnh trống."}
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang chạy lệnh: {cmd[:40]}...")
            ws = _effective_workspace(self.workspace_override)
            result = await run_shell_in_dir(cmd, ws)
            await self._log_step(
                "tool",
                f"Chạy lệnh: {cmd[:65]}",
                (result.get("stdout") or result.get("stderr") or result.get("error") or "")[:600],
                status="ok" if result.get("ok") else "error",
            )
            if self.on_files_cb:
                await self.on_files_cb()
            return result

        if name == "ask_teammate":
            teammate = str(args.get("teammate_name", "")).strip()
            question = str(args.get("question", "")).strip()
            if not self.ask_teammate_cb:
                return {"ok": False, "error": "Tính năng hỏi đồng đội đang tắt ở bước lồng nhau."}
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang hỏi {teammate}...")
            reply = await self.ask_teammate_cb(teammate, question, self.agent)
            await self._log_step("tool", f"Trao đổi với {teammate}", question[:300])
            return {"ok": True, "teammate": teammate, "answer": reply}

        if name == "read_document":
            path = str(args.get("path", ""))
            page_or_range = str(args.get("page_or_range", ""))
            max_chars = int(args.get("max_chars", 15000) or 15000)
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang đọc tài liệu {path}...")
            res = await asyncio.to_thread(
                read_document_tool, path, page_or_range, max_chars, self.workspace_override
            )
            await self._log_step(
                "tool",
                f"Đọc tài liệu {res['path']}",
                f"{res.get('returned_units', 0)}/{res.get('total_units', 0)} phần ({res.get('doc_type', '')})",
            )
            return res

        if name == "export_docx_report":
            path = str(args.get("path", ""))
            title = str(args.get("title", ""))
            markdown_content = str(args.get("markdown_content", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang xuất báo cáo Word {path}...")
            res = await asyncio.to_thread(
                export_docx_report, path, title, markdown_content, self.workspace_override
            )
            artifact = res.get("artifact")
            if artifact:
                self.created_artifacts.append(artifact)
                await self._log_step(
                    "tool",
                    f"Xuất báo cáo Word {artifact['path']}",
                    f"{artifact.get('size_bytes', 0)} bytes",
                )
            if self.on_files_cb:
                await self.on_files_cb()
            return res

        if name == "search_knowledge":
            query = str(args.get("query", "")).strip()
            top_k = int(args.get("top_k", 6) or 6)
            file_filter = str(args.get("file_filter", "")).strip()
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang tìm RAG: {query[:35]}...")
            res = await asyncio.to_thread(
                search_knowledge,
                _effective_workspace(self.workspace_override),
                query,
                top_k,
                file_filter,
                use_embeddings=True,
            )
            hits = res.get("hits") or []
            await self._log_step(
                "tool",
                f"Tìm kiếm RAG: {query[:40]}",
                f"{len(hits)} nguồn ({res.get('mode', 'fts5')})",
            )
            return res

        if name == "profile_dataset":
            path = str(args.get("path", ""))
            sample_rows = int(args.get("sample_rows", 5) or 5)
            sheet_name = str(args.get("sheet_name", ""))
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang soi dataset {path}...")
            res = await asyncio.to_thread(
                profile_dataset, path, sample_rows, sheet_name, self.workspace_override
            )
            await self._log_step(
                "tool",
                f"Soi Dataset {res['path']}",
                f"{res.get('row_count', 0)} dòng • {res.get('column_count', 0)} cột",
            )
            return res

        if name == "query_dataset_sql":
            sql_query = str(args.get("sql_query", ""))
            dataset_path = str(args.get("dataset_path", ""))
            sheet_name = str(args.get("sheet_name", ""))
            export_rel_path = str(args.get("export_rel_path", ""))
            max_rows = int(args.get("max_rows", 100) or 100)
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang chạy SQL DuckDB...")
            res = await asyncio.to_thread(
                query_dataset_sql,
                sql_query,
                dataset_path,
                sheet_name,
                export_rel_path,
                max_rows,
                self.workspace_override,
            )
            exported_artifact = res.get("exported_artifact")
            if exported_artifact:
                self.created_artifacts.append(exported_artifact)
                if self.on_files_cb:
                    await self.on_files_cb()
            await self._log_step(
                "tool",
                "Truy vấn SQL Dataset",
                f"{res.get('row_count', 0)}/{res.get('total_matched', 0)} dòng",
            )
            return res

        if name == "run_data_script":
            script_path = str(args.get("script_path") or args.get("path") or "").strip()
            timeout = float(args.get("timeout", 90.0) or 90.0)
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang chạy script {script_path}...")
            res = await run_data_script(
                script_path,
                timeout=timeout,
                workspace_override=self.workspace_override,
                progress_cb=self.on_status_cb,
            )
            generated = res.get("generated_artifacts") or []
            if generated:
                self.created_artifacts.extend(generated)
                if self.on_files_cb:
                    await self.on_files_cb()
            await self._log_step(
                "tool",
                f"Chạy script {res.get('script', script_path)}",
                f"exit {res.get('exit_code', '?')} • {len(generated)} artifact",
                status="ok" if res.get("ok") else "error",
            )
            return res

        if name == "transform_image":
            input_path = str(args.get("input_path", "")).strip()
            output_path = str(args.get("output_path", "")).strip()
            action = str(args.get("action", "")).strip()
            params = args.get("params") if isinstance(args.get("params"), dict) else {}
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang xử lý ảnh ({action})...")
            res = await asyncio.to_thread(
                transform_image,
                input_path,
                output_path,
                action,
                params,
                self.workspace_override,
            )
            artifact = res.get("artifact")
            if artifact:
                self.created_artifacts.append(artifact)
                await self._log_step(
                    "tool",
                    f"Xử lý ảnh {artifact['path']}",
                    artifact.get("summary") or f"{res.get('dimensions')}",
                )
            if self.on_files_cb:
                await self.on_files_cb()
            return res

        if name == "generate_image":
            prompt = str(args.get("prompt", "")).strip()
            output_path = str(args.get("output_path", "assets/generated.png")).strip() or "assets/generated.png"
            aspect_ratio = str(args.get("aspect_ratio", "16:9")).strip() or "16:9"
            reference_image_path = str(args.get("reference_image_path", "")).strip()
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang tạo ảnh AI...")
            res = await asyncio.to_thread(
                generate_image,
                prompt,
                output_path,
                aspect_ratio,
                reference_image_path,
                workspace_override=self.workspace_override,
            )
            artifact = res.get("artifact")
            if artifact:
                self.created_artifacts.append(artifact)
                await self._log_step(
                    "tool",
                    f"Tạo ảnh AI {artifact['path']}",
                    f"{artifact.get('size_bytes', 0)} bytes",
                )
            if self.on_files_cb:
                await self.on_files_cb()
            return res

        if name == "generate_speech_tts":
            text = str(args.get("text", "")).strip()
            output_path = str(args.get("output_path", "assets/voiceover.wav")).strip() or "assets/voiceover.wav"
            voice = str(args.get("voice", "Kore")).strip() or "Kore"
            style = str(args.get("style", "clear, natural narration")).strip()
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang tạo giọng đọc TTS...")
            res = await asyncio.to_thread(
                generate_speech_tts,
                text,
                output_path,
                voice,
                style,
                workspace_override=self.workspace_override,
            )
            artifact = res.get("artifact")
            if artifact:
                self.created_artifacts.append(artifact)
                await self._log_step(
                    "tool",
                    f"Tạo giọng đọc TTS {artifact['path']}",
                    f"Voice: {voice} • {artifact.get('size_bytes', 0)} bytes",
                )
            if self.on_files_cb:
                await self.on_files_cb()
            return res

        if name == "process_media_ffmpeg":
            operation = str(args.get("operation", "")).strip()
            raw_inputs = args.get("input_files") or []
            input_files = [str(p) for p in raw_inputs] if isinstance(raw_inputs, list) else []
            output_path = str(args.get("output_path", "")).strip()
            options = args.get("options") if isinstance(args.get("options"), dict) else {}
            if self.on_status_cb:
                await self.on_status_cb(f"{self.agent['name']} đang xử lý media FFmpeg ({operation})...")
            res = await process_media_ffmpeg(
                operation,
                input_files,
                output_path,
                options=options,
                workspace_override=self.workspace_override,
                progress_cb=self.on_status_cb,
            )
            artifact = res.get("artifact")
            if res.get("ok") and artifact:
                self.created_artifacts.append(artifact)
                if self.on_files_cb:
                    await self.on_files_cb()
            await self._log_step(
                "tool",
                f"FFmpeg {operation}: {output_path}",
                res.get("error") or (artifact.get("summary") if artifact else "OK"),
                status="ok" if res.get("ok") else "error",
            )
            return res

        return {"ok": False, "error": f"Tool không tồn tại: {name}"}
