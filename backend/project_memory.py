import hashlib
import re
from pathlib import Path
from typing import Any, Dict, List

from backend import database as db

_LINE_SUFFIX_RE = re.compile(r":L?\d+(?:-L?\d+)?$", re.IGNORECASE)


def _strip_line_suffix(source_ref: str) -> str:
    ref = (source_ref or "").strip()
    if not ref:
        return ""
    return _LINE_SUFFIX_RE.sub("", ref)


def compute_rel_file_sha256(workspace: Path, source_ref: str) -> str:
    rel = _strip_line_suffix(source_ref).replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    if not rel or ":" in rel:
        return ""

    raw_p = Path(rel)
    if raw_p.is_absolute():
        return ""

    try:
        ws_resolved = workspace.resolve()
        cur = ws_resolved
        for part in raw_p.parts:
            if part in ("", "."):
                continue
            cur = cur / part
            if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
                if not cur.resolve().is_relative_to(ws_resolved):
                    return ""
        target = (ws_resolved / raw_p).resolve()
        if not target.is_relative_to(ws_resolved):
            return ""
        if not target.exists() or not target.is_file():
            return ""
        h = hashlib.sha256()
        with target.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def record_memory(
    workspace: Path,
    category: str,
    mem_key: str,
    title: str,
    content: str,
    source_ref: str = "",
    status: str = "draft",
    created_by: str = "agent",
) -> Dict[str, Any]:
    ws_resolved = workspace.resolve()
    source_sha256 = compute_rel_file_sha256(ws_resolved, source_ref) if source_ref else ""
    return db.upsert_project_memory(
        workspace_path=str(ws_resolved),
        category=category,
        mem_key=mem_key,
        title=title,
        content=content,
        source_ref=source_ref,
        source_sha256=source_sha256,
        status=status,
        created_by=created_by,
    )


def verify_workspace_memory(workspace: Path) -> Dict[str, Any]:
    ws_resolved = workspace.resolve()
    items = db.list_project_memory(str(ws_resolved), include_stale=True)
    checked = 0
    marked_stale = 0
    result_items: List[Dict[str, Any]] = []

    for item in items:
        source_ref = item.get("source_ref", "")
        stored_sha = item.get("source_sha256", "")
        if source_ref and stored_sha:
            checked += 1
            current_sha = compute_rel_file_sha256(ws_resolved, source_ref)
            if current_sha != stored_sha:
                if item.get("status") != "stale":
                    updated = db.update_project_memory(item["id"], {"status": "stale"})
                    marked_stale += 1
                    result_items.append(updated or item)
                    continue
        result_items.append(item)

    return {
        "checked": checked,
        "marked_stale": marked_stale,
        "items": result_items,
    }


def build_memory_prompt_block(workspace: Path, limit: int = 12) -> str:
    ws_resolved = workspace.resolve()
    items = db.list_project_memory(str(ws_resolved), include_stale=False)
    if not items:
        return ""

    prioritized = sorted(
        items,
        key=lambda x: (0 if x.get("status") == "verified" else 1),
    )[:limit]

    header = f'<project_memory workspace="{ws_resolved}">\n'
    footer = "</project_memory>"
    max_total_chars = 2500
    budget = max_total_chars - len(header) - len(footer)

    lines: List[str] = []
    used = 0
    for item in prioritized:
        status = item.get("status", "draft")
        category = item.get("category", "architecture")
        mem_key = item.get("mem_key", "")
        title = str(item.get("title", "")).strip()
        content = " ".join(str(item.get("content", "")).split())
        if len(content) > 260:
            content = content[:257] + "..."
        src = str(item.get("source_ref", "")).strip()
        src_part = f" (source: {src})" if src else ""
        line = f"- [{status}] [{category}/{mem_key}] {title}: {content}{src_part}\n"
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)

    if not lines:
        return ""
    return header + "".join(lines) + footer
