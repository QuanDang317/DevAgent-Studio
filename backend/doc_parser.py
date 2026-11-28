import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import docx
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
import openpyxl
import pypdf

from backend.tools import (
    _effective_workspace,
    _get_file_lock,
    _infer_file_type,
    _resolve_safe_path,
)

SUPPORTED_DOC_EXTENSIONS: Set[str] = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".xlsm",
    ".md",
    ".txt",
    ".csv",
    ".tsv",
    ".json",
    ".jsonl",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".sql",
    ".yaml",
    ".yml",
    ".html",
    ".htm",
    ".css",
    ".xml",
    ".sh",
    ".ps1",
}

_MAX_DOC_BYTES = 50 * 1024 * 1024
_MAX_XLSX_SHEETS = 20
_XLSX_GROUP_ROWS = 40
_CODE_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx"}
_CODE_BOUNDARY_RE = re.compile(
    r"^(?:async\s+)?def\s+"
    r"|^class\s+"
    r"|^(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+"
    r"|^export\s+(?:const|let|var|class|interface|type|enum)\s+"
)
_MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*(?::?-+:?\s*)?\|?\s*$")


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ").strip()
    return s.replace("|", "\\|")


def _format_table_markdown(rows: List[List[str]]) -> str:
    if not rows:
        return ""
    col_count = max(len(r) for r in rows)
    if col_count == 0:
        return ""
    norm = [r + [""] * (col_count - len(r)) for r in rows]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for r in norm[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n".join(lines)


def _extract_pdf_sections(target: Path) -> Tuple[List[Dict[str, str]], int, bool, str]:
    reader = pypdf.PdfReader(str(target))
    total_pages = len(reader.pages)
    sections: List[Dict[str, str]] = []
    total_chars = 0

    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        total_chars += len(txt)
        if txt:
            sections.append({"locator": f"p.{idx}", "text": txt})

    avg_chars = (total_chars / total_pages) if total_pages > 0 else 0.0
    is_likely_scanned = bool(total_pages > 0 and avg_chars < 30.0)
    warning = ""
    if is_likely_scanned:
        warning = (
            "PDF có vẻ là bản scan ảnh (ít text layer). "
            "Hãy gửi ảnh chụp trang qua Vision hoặc chạy OCR cục bộ để đọc chính xác."
        )
    return sections, total_pages, is_likely_scanned, warning


def _extract_docx_sections(target: Path) -> List[Dict[str, str]]:
    doc = docx.Document(str(target))
    sections: List[Dict[str, str]] = []
    current_heading = ""
    current_lines: List[str] = []
    para_idx = 0

    def _flush_heading_block() -> None:
        nonlocal current_lines
        if current_heading and current_lines:
            sections.append(
                {
                    "locator": f"sec:{current_heading[:36]}",
                    "text": "\n\n".join(current_lines),
                }
            )
        current_lines = []

    for child in doc.element.body:
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style_name = ((para.style.name if para.style else "") or "").strip()
            style_lower = style_name.lower()
            if style_lower.startswith("heading") or style_lower == "title":
                _flush_heading_block()
                current_heading = text
                current_lines = [text]
            else:
                para_idx += 1
                if current_heading:
                    current_lines.append(text)
                else:
                    sections.append({"locator": f"p.{para_idx}", "text": text})
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = [[_clean_cell(c.text) for c in row.cells] for row in tbl.rows]
            rows = [r for r in rows if any(cell for cell in r)]
            md_tbl = _format_table_markdown(rows)
            if not md_tbl:
                continue
            if current_heading:
                current_lines.append(md_tbl)
            else:
                para_idx += 1
                sections.append({"locator": f"p.{para_idx}", "text": md_tbl})

    _flush_heading_block()
    return sections


def _extract_xlsx_sections(target: Path) -> Tuple[List[Dict[str, str]], str]:
    sections: List[Dict[str, str]] = []
    warning = ""
    wb = openpyxl.load_workbook(filename=str(target), read_only=True, data_only=True)
    try:
        sheet_names = list(wb.sheetnames)
        if len(sheet_names) > _MAX_XLSX_SHEETS:
            warning = (
                f"Workbook có {len(sheet_names)} sheets; chỉ đọc {_MAX_XLSX_SHEETS} sheets đầu tiên."
            )

        for sname in sheet_names[:_MAX_XLSX_SHEETS]:
            ws_sheet = wb[sname]
            non_empty_rows: List[Tuple[int, List[str]]] = []
            for row_idx, row in enumerate(ws_sheet.iter_rows(values_only=True), start=1):
                cleaned = [_clean_cell(v) for v in row]
                while cleaned and cleaned[-1] == "":
                    cleaned.pop()
                if any(cleaned):
                    non_empty_rows.append((row_idx, cleaned))

            if not non_empty_rows:
                continue

            header_idx, header_cells = non_empty_rows[0]
            data_rows = non_empty_rows[1:]
            if not data_rows:
                sections.append(
                    {
                        "locator": f"{sname}!R{header_idx}-{header_idx}",
                        "text": _format_table_markdown([header_cells]),
                    }
                )
                continue

            for offset in range(0, len(data_rows), _XLSX_GROUP_ROWS):
                batch = data_rows[offset : offset + _XLSX_GROUP_ROWS]
                start_r = header_idx if offset == 0 else batch[0][0]
                end_r = batch[-1][0]
                table_rows = [header_cells] + [r_cells for _, r_cells in batch]
                sections.append(
                    {
                        "locator": f"{sname}!R{start_r}-{end_r}",
                        "text": _format_table_markdown(table_rows),
                    }
                )
    finally:
        wb.close()

    return sections, warning


def _extract_markdown_sections(text: str) -> List[Dict[str, str]]:
    lines = text.splitlines()
    if not lines:
        return []

    sections: List[Dict[str, str]] = []
    start_line = 1
    buf: List[str] = []
    in_fence = False

    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and _MD_HEADING_RE.match(line) and buf:
            body = "\n".join(buf).strip()
            if body:
                sections.append({"locator": f"L{start_line}-{idx - 1}", "text": body})
            buf = [line]
            start_line = idx
            continue
        buf.append(line)

    body = "\n".join(buf).strip()
    if body:
        sections.append({"locator": f"L{start_line}-{len(lines)}", "text": body})
    return sections


def _extract_code_or_text_sections(text: str, ext: str) -> List[Dict[str, str]]:
    lines = text.splitlines()
    if not lines:
        return []

    sections: List[Dict[str, str]] = []
    is_code = ext in _CODE_EXTENSIONS
    max_block_lines = 90 if is_code else 80
    min_boundary_lines = 15

    start_line = 1
    buf: List[str] = []

    for idx, line in enumerate(lines, start=1):
        should_split = False
        if is_code and len(buf) >= min_boundary_lines and _CODE_BOUNDARY_RE.match(line):
            should_split = True
        elif len(buf) >= max_block_lines:
            should_split = True

        if should_split:
            body = "\n".join(buf).strip()
            if body:
                sections.append({"locator": f"L{start_line}-{idx - 1}", "text": body})
            buf = [line]
            start_line = idx
        else:
            buf.append(line)

    body = "\n".join(buf).strip()
    if body:
        sections.append({"locator": f"L{start_line}-{len(lines)}", "text": body})
    return sections


def extract_document_sections(target: Path, workspace: Path) -> Dict[str, Any]:
    """Extract structured, locator-tagged sections from PDF, DOCX, XLSX, Markdown, code, or text files."""
    ws_resolved = workspace.resolve()
    tgt_resolved = target.resolve()
    rel_path = tgt_resolved.relative_to(ws_resolved).as_posix()
    ext = tgt_resolved.suffix.lower()
    doc_type = _infer_file_type(tgt_resolved.name)

    is_likely_scanned = False
    warning = ""
    sections: List[Dict[str, str]] = []

    if ext == ".pdf":
        sections, total_units, is_likely_scanned, warning = _extract_pdf_sections(tgt_resolved)
    elif ext == ".docx":
        sections = _extract_docx_sections(tgt_resolved)
        total_units = len(sections)
    elif ext in {".xlsx", ".xlsm"}:
        sections, warning = _extract_xlsx_sections(tgt_resolved)
        total_units = len(sections)
    elif ext == ".md":
        text = tgt_resolved.read_text(encoding="utf-8", errors="replace")
        sections = _extract_markdown_sections(text)
        total_units = len(sections)
    else:
        text = tgt_resolved.read_text(encoding="utf-8", errors="replace")
        sections = _extract_code_or_text_sections(text, ext)
        total_units = len(sections)

    return {
        "ok": True,
        "rel_path": rel_path,
        "doc_type": doc_type,
        "sections": sections,
        "total_units": total_units,
        "is_likely_scanned": is_likely_scanned,
        "warning": warning,
    }


def _parse_int_range_spec(spec: str) -> Optional[Set[int]]:
    cleaned = spec.strip()
    if not cleaned:
        return None
    wanted: Set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            if len(bounds) == 2 and bounds[0].strip().isdigit() and bounds[1].strip().isdigit():
                lo = int(bounds[0].strip())
                hi = int(bounds[1].strip())
                if lo > hi:
                    lo, hi = hi, lo
                wanted.update(range(max(1, lo), min(hi, 100000) + 1))
        elif token.isdigit():
            val = int(token)
            if val >= 1:
                wanted.add(val)
    return wanted or None


def _filter_sections(
    sections: List[Dict[str, str]],
    ext: str,
    page_or_range: str,
) -> List[Dict[str, str]]:
    spec = (page_or_range or "").strip()
    if not spec:
        return sections

    if ext == ".pdf":
        wanted = _parse_int_range_spec(spec)
        if not wanted:
            return sections
        filtered: List[Dict[str, str]] = []
        for sec in sections:
            loc = sec["locator"]
            if loc.startswith("p.") and loc[2:].isdigit() and int(loc[2:]) in wanted:
                filtered.append(sec)
        return filtered

    if ext in {".xlsx", ".xlsm"}:
        sheet_query = spec
        row_spec = ""
        for sep in (":", "!"):
            if sep in spec:
                sheet_query, row_spec = spec.split(sep, 1)
                break
        sheet_query_norm = sheet_query.strip().lower()
        row_range: Optional[Tuple[int, int]] = None
        if row_spec.strip():
            rs = row_spec.strip().lstrip("Rr")
            if "-" in rs:
                a, b = rs.split("-", 1)
                if a.strip().isdigit() and b.strip().isdigit():
                    lo, hi = int(a.strip()), int(b.strip())
                    row_range = (min(lo, hi), max(lo, hi))
            elif rs.isdigit():
                v = int(rs)
                row_range = (v, v)

        filtered = []
        for sec in sections:
            loc = sec["locator"]
            if "!" not in loc:
                continue
            sname, rpart = loc.split("!", 1)
            if sheet_query_norm and sname.lower() != sheet_query_norm:
                continue
            if row_range is not None and rpart.startswith("R") and "-" in rpart[1:]:
                ra, rb = rpart[1:].split("-", 1)
                if ra.isdigit() and rb.isdigit():
                    s_r, e_r = int(ra), int(rb)
                    if e_r < row_range[0] or s_r > row_range[1]:
                        continue
            filtered.append(sec)
        return filtered

    wanted = _parse_int_range_spec(spec)
    if not wanted:
        return sections
    return [sec for idx, sec in enumerate(sections, start=1) if idx in wanted]


def read_document_tool(
    rel_path: str,
    page_or_range: str = "",
    max_chars: int = 15000,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Read and extract structured content from workspace documents safely with locator tags."""
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy tài liệu: {rel_path}")

    size = target.stat().st_size
    if size > _MAX_DOC_BYTES:
        raise ValueError(f"Tài liệu vượt quá giới hạn 50MB ({size:,} bytes).")

    ext = target.suffix.lower()
    if ext not in SUPPORTED_DOC_EXTENSIONS:
        raise ValueError(f"Định dạng tài liệu chưa được hỗ trợ: {ext or 'không có đuôi'}")

    with _get_file_lock(target, ws):
        extracted = extract_document_sections(target, ws)

    selected = _filter_sections(extracted["sections"], ext, page_or_range)
    limit = max(200, int(max_chars))

    parts: List[str] = []
    for sec in selected:
        parts.append(f"[{sec['locator']}]\n{sec['text']}")
    joined = "\n\n".join(parts)

    truncated = False
    if len(joined) > limit:
        joined = joined[:limit].rstrip() + "\n... [Đã cắt bớt do vượt giới hạn ký tự]"
        truncated = True

    return {
        "ok": True,
        "path": extracted["rel_path"],
        "doc_type": extracted["doc_type"],
        "total_units": extracted["total_units"],
        "returned_units": len(selected),
        "is_likely_scanned": extracted["is_likely_scanned"],
        "warning": extracted["warning"],
        "content": joined,
        "truncated": truncated,
    }


def _parse_markdown_table_block(lines: List[str], start_idx: int) -> Tuple[Optional[List[List[str]]], int]:
    """Parse a Markdown table starting at start_idx if valid; return (rows, next_idx)."""
    if start_idx + 1 >= len(lines):
        return None, start_idx
    header_line = lines[start_idx].strip()
    sep_line = lines[start_idx + 1].strip()
    if "|" not in header_line or not _TABLE_SEP_RE.match(sep_line):
        return None, start_idx

    def _split_row(raw: str) -> List[str]:
        stripped = raw.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        return [c.strip() for c in stripped.split("|")]

    rows = [_split_row(header_line)]
    idx = start_idx + 2
    while idx < len(lines):
        cur = lines[idx].strip()
        if not cur or "|" not in cur:
            break
        rows.append(_split_row(cur))
        idx += 1
    return rows, idx


def export_docx_report(
    rel_path: str,
    title: str,
    markdown_content: str,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Render Markdown content into a formatted Word (.docx) file atomically inside the workspace."""
    cleaned_path = (rel_path or "").strip()
    if not cleaned_path:
        raise ValueError("Đường dẫn file xuất không được để trống.")
    if not cleaned_path.lower().endswith(".docx"):
        cleaned_path = f"{cleaned_path}.docx"

    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(cleaned_path, workspace_override=ws)
    lock = _get_file_lock(target, ws)

    doc = docx.Document()
    if title and title.strip():
        doc.add_heading(title.strip(), level=0)

    lines = (markdown_content or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    idx = 0
    total = len(lines)

    while idx < total:
        line = lines[idx]
        stripped = line.strip()

        if not stripped:
            idx += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            idx += 1
            code_lines: List[str] = []
            while idx < total and not lines[idx].strip().startswith("```"):
                code_lines.append(lines[idx])
                idx += 1
            if idx < total and lines[idx].strip().startswith("```"):
                idx += 1
            p = doc.add_paragraph()
            run = p.add_run("\n".join(code_lines))
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
            continue

        # Markdown table
        tbl_rows, next_idx = _parse_markdown_table_block(lines, idx)
        if tbl_rows:
            col_count = max(len(r) for r in tbl_rows)
            table = doc.add_table(rows=len(tbl_rows), cols=col_count)
            try:
                table.style = "Table Grid"
            except Exception:
                pass
            for r_i, row_vals in enumerate(tbl_rows):
                for c_i in range(col_count):
                    val = row_vals[c_i] if c_i < len(row_vals) else ""
                    cell = table.cell(r_i, c_i)
                    cell.text = val
                    if r_i == 0 and cell.paragraphs:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
            idx = next_idx
            continue

        # Headings
        if stripped.startswith("### "):
            doc.add_heading(stripped[4:].strip(), level=3)
            idx += 1
            continue
        if stripped.startswith("## "):
            doc.add_heading(stripped[3:].strip(), level=2)
            idx += 1
            continue
        if stripped.startswith("# "):
            doc.add_heading(stripped[2:].strip(), level=1)
            idx += 1
            continue

        # Lists
        if stripped.startswith("- ") or stripped.startswith("* "):
            doc.add_paragraph(stripped[2:].strip(), style="List Bullet")
            idx += 1
            continue

        num_match = re.match(r"^\d+\.\s+(.+)$", stripped)
        if num_match:
            doc.add_paragraph(num_match.group(1).strip(), style="List Number")
            idx += 1
            continue

        # Regular paragraph (merge consecutive plain text lines)
        para_lines = [stripped]
        idx += 1
        while idx < total:
            nxt = lines[idx].strip()
            if (
                not nxt
                or nxt.startswith("#")
                or nxt.startswith("```")
                or nxt.startswith("- ")
                or nxt.startswith("* ")
                or re.match(r"^\d+\.\s+", nxt)
                or ("|" in nxt and idx + 1 < total and _TABLE_SEP_RE.match(lines[idx + 1].strip()))
            ):
                break
            para_lines.append(nxt)
            idx += 1
        doc.add_paragraph(" ".join(para_lines))

    with lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".crew_tmp_", suffix=".docx", dir=str(target.parent))
        os.close(fd)
        try:
            doc.save(tmp_name)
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
            "ok": True,
            "artifact": {
                "filename": target.name,
                "path": rel,
                "size_bytes": stat.st_size,
                "file_type": "Word DOCX",
                "updated_at": stat.st_mtime,
            },
        }
