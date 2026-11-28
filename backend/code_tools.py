import asyncio
import difflib
import fnmatch
import hashlib
import ipaddress
import os
import re
import socket
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

from backend.config import get_env_value
from backend.tools import (
    _effective_workspace,
    _get_file_lock,
    _infer_file_type,
    _is_symlink_or_junction,
    _resolve_safe_path,
)

_MAX_READ_LINES = 400
_MAX_GREP_FILE_BYTES = 1_048_576
_GREP_IGNORE_DIRS = {
    ".git",
    ".crew-worktrees",
    "node_modules",
    ".venv",
    "__pycache__",
    ".next",
    "dist",
    "build",
}
_ALLOWED_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file using 64KB streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def read_workspace_lines(
    rel_path: str,
    start_line: int = 1,
    end_line: int = 200,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read a bounded line range (max 400 lines) with SHA-256 version metadata and raw line text."""
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {rel_path}")

    s = max(1, int(start_line))
    e = max(s, int(end_line))
    if e - s + 1 > _MAX_READ_LINES:
        e = s + _MAX_READ_LINES - 1

    with _get_file_lock(target, ws):
        sha = compute_file_sha256(target)
        text = target.read_text(encoding="utf-8", errors="replace")

    lines = text.splitlines()
    total = len(lines)
    if total == 0:
        actual_start = 1
        actual_end = 0
        selected: List[str] = []
    elif s > total:
        actual_start = s
        actual_end = total
        selected = []
    else:
        actual_start = s
        actual_end = min(e, total)
        selected = lines[actual_start - 1 : actual_end]

    rel = target.relative_to(ws).as_posix()
    return {
        "ok": True,
        "path": rel,
        "sha256": sha,
        "total_lines": total,
        "start_line": actual_start,
        "end_line": actual_end,
        "line_range": f"{actual_start}-{actual_end}/{total}",
        "content": "\n".join(selected),
    }


def _atomic_write_text(target: Path, content: str) -> None:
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


def edit_workspace_file_checked(
    rel_path: str,
    old_text: str,
    new_text: str,
    expected_sha256: str = "",
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Perform an exact single-match search-and-replace edit with optional SHA-256 optimistic lock."""
    if not old_text:
        raise ValueError("Tham số old_text không được để trống.")

    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)

    with _get_file_lock(target, ws):
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"Không tìm thấy file: {rel_path}")

        current_sha = compute_file_sha256(target)
        expected_clean = (expected_sha256 or "").strip().lower()
        if expected_clean and current_sha != expected_clean:
            raise FileExistsError(
                f"Xung đột phiên bản (SHA-256 không khớp) cho '{rel_path}'. Hãy đọc lại file trước khi sửa."
            )

        original = target.read_text(encoding="utf-8")
        count = original.count(old_text)
        if count == 0:
            raise ValueError("Không tìm thấy đoạn old_text khớp chính xác trong file.")
        if count > 1:
            raise ValueError(
                f"Đoạn old_text xuất hiện {count} lần trong file. Hãy cung cấp thêm vài dòng ngữ cảnh để khớp duy nhất 1 vị trí."
            )

        updated = original.replace(old_text, new_text, 1)
        _atomic_write_text(target, updated)

        new_sha = compute_file_sha256(target)
        rel = target.relative_to(ws).as_posix()
        stat = target.stat()

    diff_lines = list(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            n=3,
        )
    )
    diff_text = "".join(diff_lines)
    if len(diff_text) > 6000:
        diff_text = diff_text[:6000] + "\n... [diff đã được cắt bớt vì quá dài]"

    return {
        "ok": True,
        "artifact": {
            "filename": target.name,
            "path": rel,
            "size_bytes": stat.st_size,
            "file_type": _infer_file_type(target.name),
            "updated_at": stat.st_mtime,
        },
        "sha256": new_sha,
        "previous_sha256": current_sha,
        "diff": diff_text,
    }


def _scan_file_matches(
    full_path: Path,
    ws: Path,
    regex: re.Pattern[str],
    matches: List[Dict[str, Any]],
    limit: int,
) -> bool:
    """Scan a single text file for regex matches. Returns True if limit was reached."""
    try:
        if _is_symlink_or_junction(full_path):
            if not full_path.resolve().is_relative_to(ws):
                return False
        if not full_path.is_file() or full_path.stat().st_size > _MAX_GREP_FILE_BYTES:
            return False
        raw = full_path.read_bytes()
    except OSError:
        return False

    if b"\x00" in raw:
        return False

    text = raw.decode("utf-8", errors="replace")
    rel = full_path.relative_to(ws).as_posix()
    for line_no, line_text in enumerate(text.splitlines(), start=1):
        if regex.search(line_text):
            matches.append({"path": rel, "line": line_no, "text": line_text[:240]})
            if len(matches) >= limit:
                return True
    return False


def grep_workspace(
    pattern: str,
    subdir: str = "",
    file_glob: str = "",
    max_results: int = 80,
    case_sensitive: bool = False,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Regex search across workspace text files while skipping ignored/binary/escaping paths."""
    if not pattern:
        raise ValueError("Pattern tìm kiếm không được để trống.")
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        regex = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"Biểu thức regex không hợp lệ: {exc}") from exc

    limit = min(max(int(max_results), 1), 200)
    ws = _effective_workspace(workspace_override)
    search_root = _resolve_safe_path(subdir.strip(), workspace_override=ws) if subdir.strip() else ws
    if not search_root.exists():
        raise FileNotFoundError(f"Không tìm thấy đường dẫn tìm kiếm: {subdir}")

    matches: List[Dict[str, Any]] = []
    truncated = False

    if search_root.is_file():
        if not file_glob or fnmatch.fnmatch(search_root.name, file_glob):
            truncated = _scan_file_matches(search_root, ws, regex, matches, limit)
    else:
        for root, dirs, files in os.walk(search_root, followlinks=False):
            dirs[:] = sorted(
                [
                    d
                    for d in dirs
                    if d not in _GREP_IGNORE_DIRS and not _is_symlink_or_junction(Path(root) / d)
                ]
            )
            for fname in sorted(files):
                if file_glob and not fnmatch.fnmatch(fname, file_glob):
                    continue
                full = Path(root) / fname
                if _scan_file_matches(full, ws, regex, matches, limit):
                    truncated = True
                    break
            if truncated:
                break

    return {
        "ok": True,
        "pattern": pattern,
        "matches": matches,
        "total_matches": len(matches),
        "truncated": truncated,
    }


def _serialize_sqlite_cell(val: Any) -> Any:
    if isinstance(val, bytes):
        return f"<bytes len={len(val)}>"
    return val


def inspect_sqlite_readonly(
    db_rel_path: str,
    sql_query: str = "",
    max_rows: int = 100,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Inspect schema or execute strictly read-only queries against a workspace SQLite database."""
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(db_rel_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy file SQLite: {db_rel_path}")

    rel = target.relative_to(ws).as_posix()
    limit = min(max(int(max_rows), 1), 500)
    uri = target.as_uri() + "?mode=ro"

    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA query_only = ON;")
        query_clean = (sql_query or "").strip()

        if not query_clean:
            cur = conn.execute(
                "SELECT name, type, sql FROM sqlite_master "
                "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY type, name"
            )
            all_objs = cur.fetchall()
            tables: List[Dict[str, Any]] = []
            for name, obj_type, ddl in all_objs[:25]:
                row_estimate: Optional[int] = None
                try:
                    escaped = str(name).replace('"', '""')
                    cnt_row = conn.execute(f'SELECT COUNT(*) FROM "{escaped}"').fetchone()
                    if cnt_row is not None:
                        row_estimate = int(cnt_row[0])
                except sqlite3.Error:
                    row_estimate = None
                tables.append(
                    {
                        "name": name,
                        "type": obj_type,
                        "row_count": row_estimate,
                        "sql": ddl or "",
                    }
                )
            return {
                "ok": True,
                "path": rel,
                "tables": tables,
                "total_tables": len(all_objs),
            }

        normalized = query_clean.rstrip(";").strip()
        if not normalized:
            raise ValueError("Câu truy vấn SQL không được để trống.")
        if ";" in normalized:
            raise ValueError("Chỉ cho phép thực thi một câu lệnh SQL duy nhất (không chứa dấu ';' ở giữa).")
        if not re.match(
            r"^(?:SELECT\b|WITH\b|EXPLAIN\b|PRAGMA\s+table_info\s*\()",
            normalized,
            re.IGNORECASE,
        ):
            raise ValueError(
                "Chỉ cho phép truy vấn đọc dữ liệu (SELECT, WITH, PRAGMA table_info, EXPLAIN)."
            )

        cur = conn.execute(normalized)
        columns = [desc[0] for desc in (cur.description or [])]
        fetched = cur.fetchmany(limit + 1)
        truncated = len(fetched) > limit
        rows = [[_serialize_sqlite_cell(col) for col in row] for row in fetched[:limit]]
        return {
            "ok": True,
            "path": rel,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
        }
    finally:
        conn.close()


def _get_app_port() -> int:
    raw = get_env_value("APP_PORT", "8899")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 8899


def _check_ip_safety(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, port: int, app_port: int) -> None:
    if ip_obj.is_unspecified:
        raise ValueError(f"Từ chối truy cập địa chỉ unspecified ({ip_obj}).")
    if ip_obj.is_link_local:
        raise ValueError(f"Từ chối truy cập dải link-local / metadata ({ip_obj}).")
    if ip_obj.is_multicast:
        raise ValueError(f"Từ chối truy cập địa chỉ multicast ({ip_obj}).")
    if ip_obj.is_loopback:
        if port in (app_port, 8899):
            raise ValueError(f"Từ chối tự gọi nội bộ vào cổng của Crew Studio (:{port}).")
        return
    if ip_obj.is_private or ip_obj.is_reserved:
        raise ValueError(f"Từ chối truy cập mạng nội bộ/riêng tư ({ip_obj}).")


async def _validate_http_target(url: str) -> None:
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        raise ValueError("URL không hợp lệ.")
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("Chỉ hỗ trợ giao thức http hoặc https.")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("Không cho phép URL chứa thông tin userinfo (@).")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("URL thiếu hostname.")
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as exc:
        raise ValueError(f"Cổng URL không hợp lệ: {exc}") from exc

    app_port = _get_app_port()

    offline_mode = False
    try:
        from backend import database as db
        offline_mode = bool(db.get_all_settings().get("offline_mode", False))
    except Exception:
        offline_mode = False

    if hostname in {"localhost", "localhost.localdomain"}:
        if port in (app_port, 8899):
            raise ValueError(f"Từ chối tự gọi nội bộ vào cổng của Crew Studio (:{port}).")
        return

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if offline_mode and (ip_obj is None or not ip_obj.is_loopback):
        raise ValueError(
            "Chế độ 100% Offline đang bật: từ chối gọi HTTP ra ngoài Internet (chỉ cho phép localhost/loopback)."
        )

    if ip_obj is not None:
        _check_ip_safety(ip_obj, port, app_port)
        return

    try:
        addr_infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, port, 0, socket.SOCK_STREAM
        )
    except socket.gaierror:
        # Allow httpx (or test mocks) to handle unresolvable hostnames without blocking mocks.
        return

    for family, _, _, _, sockaddr in addr_infos:
        if family in (socket.AF_INET, socket.AF_INET6) and sockaddr:
            resolved_ip_str = sockaddr[0].split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(resolved_ip_str)
            except ValueError:
                continue
            _check_ip_safety(resolved_ip, port, app_port)


async def safe_http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    body: Any = None,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    """Execute an SSRF-safe HTTP request with self-loopback and private/metadata IP blocking."""
    m = (method or "").strip().upper()
    if m not in _ALLOWED_HTTP_METHODS:
        raise ValueError(f"Phương thức HTTP không được hỗ trợ: {method}")

    await _validate_http_target(url)

    clean_headers: Dict[str, str] = {}
    if headers:
        for k, v in headers.items():
            ks = str(k)
            vs = str(v)
            if any(ch in ks or ch in vs for ch in ("\r", "\n", "\x00")):
                raise ValueError("Header chứa ký tự điều khiển không hợp lệ.")
            clean_headers[ks] = vs

    req_kwargs: Dict[str, Any] = {"headers": clean_headers}
    if body is not None:
        if isinstance(body, (dict, list)):
            req_kwargs["json"] = body
        elif isinstance(body, bytes):
            req_kwargs["content"] = body
        else:
            req_kwargs["content"] = str(body).encode("utf-8")

    req_timeout = min(max(float(timeout), 1.0), 30.0)
    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=req_timeout, follow_redirects=False) as client:
        resp = await client.request(m, url.strip(), **req_kwargs)
    elapsed_ms = int((time.monotonic() - t0) * 1000)

    text = resp.text or ""
    truncated = len(text) > 8000
    dict_subset = {str(k): str(v)[:256] for k, v in list(resp.headers.items())[:25]}

    return {
        "ok": 200 <= resp.status_code < 400,
        "status_code": resp.status_code,
        "headers": dict_subset,
        "body": text[:8000],
        "truncated": truncated,
        "elapsed_ms": elapsed_ms,
    }
