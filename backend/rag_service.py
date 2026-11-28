import hashlib
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import numpy as np
from google import genai
from google.genai import types

from backend import database as db
from backend.config import get_env_value
from backend.doc_parser import SUPPORTED_DOC_EXTENSIONS, extract_document_sections
from backend.tools import _effective_workspace, _is_symlink_or_junction

_IGNORE_DIRS = {
    ".git",
    ".crew-worktrees",
    "node_modules",
    ".venv",
    "__pycache__",
    ".next",
    "dist",
    "build",
}
_MAX_INDEX_FILE_BYTES = 20 * 1024 * 1024
_EMBED_DIM_DEFAULT = 768
_EMBED_BATCH_SIZE = 32
_FTS_RESERVED_OPERATORS = {"AND", "OR", "NOT", "NEAR"}


def ensure_rag_schema() -> None:
    """Create additive SQLite tables, FTS5 index, and secondary indexes for Local Hybrid RAG."""
    with db.get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS rag_documents (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                doc_type TEXT NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0,
                indexed_at TEXT NOT NULL,
                UNIQUE(workspace_path, rel_path)
            );

            CREATE TABLE IF NOT EXISTS rag_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                workspace_path TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                locator TEXT NOT NULL,
                content TEXT NOT NULL,
                token_est INTEGER NOT NULL DEFAULT 0,
                embedding_blob BLOB,
                embedding_dim INTEGER NOT NULL DEFAULT 0,
                embedding_model TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(doc_id) REFERENCES rag_documents(id) ON DELETE CASCADE
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                content,
                rel_path,
                locator,
                content='rag_chunks',
                content_rowid='id',
                tokenize='unicode61'
            );

            CREATE INDEX IF NOT EXISTS idx_rag_docs_ws
                ON rag_documents(workspace_path);
            CREATE INDEX IF NOT EXISTS idx_rag_chunks_ws_doc
                ON rag_chunks(workspace_path, doc_id);
            """
        )


def _split_long_text(text: str, max_chars: int, overlap_chars: int) -> List[str]:
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    step_floor = max(1, max_chars - max(0, overlap_chars))
    pieces: List[str] = []
    start = 0
    total = len(cleaned)

    while start < total:
        end = min(total, start + max_chars)
        if end < total:
            # Prefer breaking cleanly on paragraph, line, or whitespace boundary
            min_break = start + max(1, max_chars // 2)
            split_at = cleaned.rfind("\n\n", min_break, end)
            if split_at == -1:
                split_at = cleaned.rfind("\n", min_break, end)
            if split_at == -1:
                split_at = cleaned.rfind(" ", min_break, end)
            if split_at > start:
                end = split_at

        part = cleaned[start:end].strip()
        if part:
            pieces.append(part)
        if end >= total:
            break

        next_start = max(end - max(0, overlap_chars), start + min(step_floor, max(1, end - start)))
        if next_start <= start:
            next_start = end
        start = next_start

    return pieces


def chunk_sections(
    sections: List[Dict[str, str]],
    max_chars: int = 2400,
    overlap_chars: int = 320,
) -> List[Dict[str, Any]]:
    """Group or split extracted sections into ~600-750 token chunks with overlap and first locator."""
    max_c = max(200, int(max_chars))
    ovl_c = max(0, min(int(overlap_chars), max_c // 2))

    chunks: List[Dict[str, Any]] = []
    buf_text = ""
    buf_locator = ""

    def _emit(locator: str, content: str) -> None:
        text_clean = content.strip()
        if not text_clean:
            return
        chunks.append(
            {
                "locator": locator or "doc",
                "content": text_clean,
                "token_est": max(1, len(text_clean) // 4),
            }
        )

    for sec in sections:
        sec_text = (sec.get("text") or "").strip()
        sec_loc = (sec.get("locator") or "doc").strip()
        if not sec_text:
            continue

        if len(sec_text) > max_c:
            if buf_text:
                _emit(buf_locator, buf_text)
                buf_text = ""
                buf_locator = ""
            for piece in _split_long_text(sec_text, max_c, ovl_c):
                _emit(sec_loc, piece)
            continue

        if not buf_text:
            buf_text = sec_text
            buf_locator = sec_loc
            continue

        candidate = f"{buf_text}\n\n{sec_text}"
        if len(candidate) <= max_c:
            buf_text = candidate
        else:
            _emit(buf_locator, buf_text)
            tail = buf_text[-ovl_c:].lstrip() if ovl_c > 0 else ""
            if tail and len(tail) + len(sec_text) + 2 <= max_c:
                buf_text = f"{tail}\n\n{sec_text}"
            else:
                buf_text = sec_text
            buf_locator = sec_loc

    if buf_text:
        _emit(buf_locator, buf_text)

    return chunks


def _normalize_vec_to_bytes(values: Any) -> Tuple[bytes, int]:
    arr = np.asarray(values, dtype=np.float32)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError("Embedding vector must be a non-empty 1D array.")
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr.tobytes(), int(arr.size)


def _embed_via_gemini(texts: List[str], api_key: str) -> Optional[Tuple[List[Optional[bytes]], int, str]]:
    try:
        client = genai.Client(api_key=api_key)
        blobs: List[Optional[bytes]] = []
        dim = 0
        for i in range(0, len(texts), _EMBED_BATCH_SIZE):
            batch = texts[i : i + _EMBED_BATCH_SIZE]
            resp = client.models.embed_content(
                model="gemini-embedding-001",
                contents=batch,
                config=types.EmbedContentConfig(output_dimensionality=_EMBED_DIM_DEFAULT),
            )
            embeddings = getattr(resp, "embeddings", None) or []
            if len(embeddings) != len(batch):
                return None
            for emb in embeddings:
                vals = getattr(emb, "values", None)
                if not vals:
                    return None
                blob, vec_dim = _normalize_vec_to_bytes(vals)
                dim = vec_dim
                blobs.append(blob)
            tokens_est = sum(max(1, len(t) // 4) for t in batch)
            try:
                db.log_usage(
                    "rag_indexer",
                    "gemini",
                    "gemini-embedding-001",
                    tokens_in=tokens_est,
                    tokens_out=0,
                    cost_usd=0.0,
                    status="ok",
                )
            except Exception:
                pass
        return blobs, dim, "gemini-embedding-001"
    except Exception:
        return None


def _embed_via_ollama(texts: List[str]) -> Optional[Tuple[List[Optional[bytes]], int, str]]:
    raw_base = get_env_value("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    base = raw_base[:-3] if raw_base.endswith("/v1") else raw_base
    if not base:
        return None

    try:
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=3.0)) as client:
            # Prefer modern /api/embed batch endpoint
            blobs: List[Optional[bytes]] = []
            dim = 0
            resp = client.post(
                f"{base}/api/embed",
                json={"model": "nomic-embed-text", "input": texts[:_EMBED_BATCH_SIZE]},
            )
            if resp.status_code == 200:
                first_vecs = resp.json().get("embeddings") or []
                if len(first_vecs) == len(texts[:_EMBED_BATCH_SIZE]):
                    for v in first_vecs:
                        blob, vec_dim = _normalize_vec_to_bytes(v)
                        dim = vec_dim
                        blobs.append(blob)
                    for i in range(_EMBED_BATCH_SIZE, len(texts), _EMBED_BATCH_SIZE):
                        batch = texts[i : i + _EMBED_BATCH_SIZE]
                        r2 = client.post(
                            f"{base}/api/embed",
                            json={"model": "nomic-embed-text", "input": batch},
                        )
                        if r2.status_code != 200:
                            return None
                        vecs = r2.json().get("embeddings") or []
                        if len(vecs) != len(batch):
                            return None
                        for v in vecs:
                            blob, vec_dim = _normalize_vec_to_bytes(v)
                            dim = vec_dim
                            blobs.append(blob)
                    return blobs, dim, "ollama/nomic-embed-text"

            # Legacy /api/embeddings single-prompt endpoint
            blobs = []
            for text in texts:
                r_old = client.post(
                    f"{base}/api/embeddings",
                    json={"model": "nomic-embed-text", "prompt": text},
                )
                if r_old.status_code != 200:
                    return None
                vec = r_old.json().get("embedding")
                if not vec:
                    return None
                blob, vec_dim = _normalize_vec_to_bytes(vec)
                dim = vec_dim
                blobs.append(blob)
            return blobs, dim, "ollama/nomic-embed-text"
    except Exception:
        return None


def embed_texts(
    texts: List[str],
    allow_remote: bool = True,
) -> Tuple[List[Optional[bytes]], int, str]:
    """Compute L2-normalized float32 embeddings (768d Gemini MRL -> Ollama -> FTS5-only fallback)."""
    if not texts:
        return [], 0, ""
    if not allow_remote:
        return [None] * len(texts), 0, ""

    try:
        all_settings = db.get_all_settings()
        demo_mode = bool(all_settings.get("demo_mode", False))
        offline_mode = bool(all_settings.get("offline_mode", False))
    except Exception:
        demo_mode = False
        offline_mode = False

    api_key = get_env_value("GEMINI_API_KEY", "").strip()
    if api_key and not demo_mode and not offline_mode:
        gem_res = _embed_via_gemini(texts, api_key)
        if gem_res is not None:
            return gem_res

    ollama_res = _embed_via_ollama(texts)
    if ollama_res is not None:
        return ollama_res

    return [None] * len(texts), 0, ""


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _delete_doc_and_fts(conn: Any, doc_id: str) -> None:
    rows = conn.execute(
        "SELECT id, content, rel_path, locator FROM rag_chunks WHERE doc_id = ?",
        (doc_id,),
    ).fetchall()
    for row in rows:
        conn.execute(
            "INSERT INTO rag_chunks_fts(rag_chunks_fts, rowid, content, rel_path, locator) "
            "VALUES('delete', ?, ?, ?, ?)",
            (row["id"], row["content"], row["rel_path"], row["locator"]),
        )
    conn.execute("DELETE FROM rag_chunks WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM rag_documents WHERE id = ?", (doc_id,))


def _emit_progress(progress_cb: Optional[Callable[[int, str], Any]], pct: int, msg: str) -> None:
    if progress_cb is not None:
        try:
            progress_cb(int(pct), msg)
        except Exception:
            pass


def _scan_workspace_docs(ws: Path) -> List[Tuple[str, Path, str]]:
    found: List[Tuple[str, Path, str]] = []
    for root, dirs, files in os.walk(ws, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs if d not in _IGNORE_DIRS and not _is_symlink_or_junction(Path(root) / d)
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
            if full.suffix.lower() not in SUPPORTED_DOC_EXTENSIONS:
                continue
            try:
                if full.stat().st_size > _MAX_INDEX_FILE_BYTES:
                    continue
                sha = _compute_sha256(full)
            except OSError:
                continue
            rel = (rel_root / fname).as_posix() if str(rel_root) != "." else fname
            found.append((rel, full, sha))
    return found


def index_workspace(
    workspace: Path,
    use_embeddings: bool = True,
    progress_cb: Optional[Callable[[int, str], Any]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """Incrementally index workspace documents into SQLite FTS5 and optional 768d embeddings."""
    t0 = time.perf_counter()
    ws = _effective_workspace(workspace)
    ws_key = str(ws)
    ensure_rag_schema()

    indexed_files = 0
    backfilled_files = 0
    skipped_files = 0
    removed_files = 0
    failed_files: List[Dict[str, str]] = []
    used_models: set[str] = set()

    def _is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    def _build_result(cancelled: bool = False) -> Dict[str, Any]:
        with db.get_conn() as conn:
            tot_docs = conn.execute(
                "SELECT COUNT(*) AS cnt FROM rag_documents WHERE workspace_path = ?",
                (ws_key,),
            ).fetchone()["cnt"]
            tot_chunks = conn.execute(
                "SELECT COUNT(*) AS cnt FROM rag_chunks WHERE workspace_path = ?",
                (ws_key,),
            ).fetchone()["cnt"]
            emb_row = conn.execute(
                "SELECT embedding_model, embedding_dim FROM rag_chunks "
                "WHERE workspace_path = ? AND embedding_dim > 0 ORDER BY id DESC LIMIT 1",
                (ws_key,),
            ).fetchone()

        if emb_row and emb_row["embedding_model"]:
            embedding_mode = f"{emb_row['embedding_model']} ({emb_row['embedding_dim']}d)"
        elif used_models:
            embedding_mode = ", ".join(sorted(used_models))
        else:
            embedding_mode = "fts5-only"

        if not cancelled:
            final_msg = (
                f"Hoàn tất lập chỉ mục với {len(failed_files)} tệp lỗi."
                if failed_files
                else "Hoàn tất lập chỉ mục tri thức cục bộ."
            )
            _emit_progress(progress_cb, 100, final_msg)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        res: Dict[str, Any] = {
            "ok": False if cancelled else len(failed_files) == 0,
            "workspace": ws_key,
            "indexed_files": indexed_files,
            "backfilled_files": backfilled_files,
            "skipped_files": skipped_files,
            "removed_files": removed_files,
            "failed_files": failed_files,
            "failed_count": len(failed_files),
            "total_docs": int(tot_docs),
            "total_chunks": int(tot_chunks),
            "embedding_mode": embedding_mode,
            "elapsed_ms": elapsed_ms,
        }
        if cancelled:
            res["cancelled"] = True
        elif failed_files:
            res["partial"] = True
        return res

    if _is_cancelled():
        return _build_result(cancelled=True)

    _emit_progress(progress_cb, 5, "Đang quét danh sách tài liệu trong workspace...")
    disk_docs = _scan_workspace_docs(ws)
    disk_map = {rel: (full, sha) for rel, full, sha in disk_docs}

    with db.get_conn() as conn:
        existing_rows = conn.execute(
            "SELECT id, rel_path, sha256 FROM rag_documents WHERE workspace_path = ?",
            (ws_key,),
        ).fetchall()
        chunk_meta_rows = conn.execute(
            "SELECT doc_id, embedding_dim, embedding_model, (embedding_blob IS NULL) AS is_null "
            "FROM rag_chunks WHERE workspace_path = ?",
            (ws_key,),
        ).fetchall()
    existing_map = {r["rel_path"]: {"id": r["id"], "sha256": r["sha256"]} for r in existing_rows}

    doc_vec_info: Dict[str, Dict[str, Any]] = {}
    for cr in chunk_meta_rows:
        did = cr["doc_id"]
        info = doc_vec_info.setdefault(did, {"chunk_count": 0, "has_missing_vec": False, "models": set()})
        info["chunk_count"] += 1
        emb_model = (cr["embedding_model"] or "").strip()
        emb_dim = int(cr["embedding_dim"] or 0)
        if bool(cr["is_null"]) or emb_dim <= 0 or not emb_model:
            info["has_missing_vec"] = True
        if emb_model:
            info["models"].add(emb_model)

    removed_paths = [rel for rel in existing_map if rel not in disk_map]
    if removed_paths:
        with db.get_conn() as conn:
            for rel in removed_paths:
                _delete_doc_and_fts(conn, existing_map[rel]["id"])
                removed_files += 1

    to_index: List[Tuple[str, Path, str, Optional[str]]] = []
    unchanged_missing_vec: List[Tuple[str, str]] = []
    unchanged_with_vec: List[Tuple[str, str, set[str]]] = []
    for rel, full, sha in disk_docs:
        prev = existing_map.get(rel)
        if prev and prev["sha256"] == sha:
            if not use_embeddings:
                skipped_files += 1
            else:
                vinfo = doc_vec_info.get(prev["id"])
                if not vinfo or vinfo["chunk_count"] == 0:
                    skipped_files += 1
                elif vinfo["has_missing_vec"]:
                    unchanged_missing_vec.append((rel, prev["id"]))
                else:
                    unchanged_with_vec.append((rel, prev["id"], vinfo["models"]))
        else:
            to_index.append((rel, full, sha, prev["id"] if prev else None))

    detected_model: Optional[str] = None
    embed_unavailable = not use_embeddings
    total_todo = len(to_index) + len(unchanged_missing_vec)
    progress_step = 0

    for rel, full, sha, old_doc_id in to_index:
        if _is_cancelled():
            return _build_result(cancelled=True)
        progress_step += 1
        pct = 10 + int((progress_step / max(1, total_todo)) * 85)
        _emit_progress(progress_cb, pct, f"Đang lập chỉ mục ({progress_step}/{total_todo}): {rel}")
        try:
            extracted = extract_document_sections(full, ws)
            chunks = chunk_sections(extracted["sections"])
        except Exception as exc:
            failed_files.append({"path": rel, "error": str(exc)[:300]})
            continue

        texts = [c["content"] for c in chunks]
        if texts and use_embeddings and not embed_unavailable:
            blobs, dim, model_name = embed_texts(texts, allow_remote=True)
            if dim <= 0 or not model_name or not blobs or any(b is None for b in blobs):
                embed_unavailable = True
            else:
                detected_model = model_name
                used_models.add(model_name)
        else:
            blobs, dim, model_name = [None] * len(texts), 0, ""

        doc_id = str(uuid.uuid4())
        now = db.utc_now()
        with db.get_conn() as conn:
            if old_doc_id:
                _delete_doc_and_fts(conn, old_doc_id)
            conn.execute(
                """
                INSERT INTO rag_documents (id, workspace_path, rel_path, sha256, doc_type, chunk_count, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (doc_id, ws_key, rel, sha, extracted["doc_type"], len(chunks), now),
            )
            for c_idx, chunk in enumerate(chunks):
                blob = blobs[c_idx] if c_idx < len(blobs) else None
                c_dim = dim if blob is not None else 0
                c_model = model_name if blob is not None else ""
                cur = conn.execute(
                    """
                    INSERT INTO rag_chunks (
                        doc_id, workspace_path, rel_path, chunk_index, locator, content,
                        token_est, embedding_blob, embedding_dim, embedding_model
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        ws_key,
                        rel,
                        c_idx,
                        chunk["locator"],
                        chunk["content"],
                        chunk["token_est"],
                        blob,
                        c_dim,
                        c_model,
                    ),
                )
                rowid = cur.lastrowid
                conn.execute(
                    "INSERT INTO rag_chunks_fts(rowid, content, rel_path, locator) VALUES (?, ?, ?, ?)",
                    (rowid, chunk["content"], rel, chunk["locator"]),
                )
        indexed_files += 1

    def _reembed_existing_doc(doc_id: str) -> Optional[str]:
        with db.get_conn() as conn:
            chunk_rows = conn.execute(
                "SELECT id, content FROM rag_chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                (doc_id,),
            ).fetchall()
        if not chunk_rows:
            return ""
        texts = [c["content"] for c in chunk_rows]
        blobs, dim, model_name = embed_texts(texts, allow_remote=True)
        if dim <= 0 or not model_name or not blobs or len(blobs) != len(chunk_rows) or any(b is None for b in blobs):
            return None
        now = db.utc_now()
        with db.get_conn() as conn:
            for chunk_row, blob in zip(chunk_rows, blobs):
                conn.execute(
                    "UPDATE rag_chunks SET embedding_blob = ?, embedding_dim = ?, embedding_model = ? WHERE id = ?",
                    (blob, dim, model_name, chunk_row["id"]),
                )
            conn.execute(
                "UPDATE rag_documents SET indexed_at = ? WHERE id = ?",
                (now, doc_id),
            )
        return model_name

    if use_embeddings and unchanged_missing_vec:
        for idx_u, (rel, doc_id) in enumerate(unchanged_missing_vec):
            if _is_cancelled():
                return _build_result(cancelled=True)
            if embed_unavailable:
                skipped_files += len(unchanged_missing_vec) - idx_u
                break
            progress_step += 1
            pct = 10 + int((progress_step / max(1, total_todo)) * 85)
            _emit_progress(progress_cb, pct, f"Đang bổ sung vector ({progress_step}/{total_todo}): {rel}")
            res_model = _reembed_existing_doc(doc_id)
            if res_model is None:
                embed_unavailable = True
                skipped_files += len(unchanged_missing_vec) - idx_u
                break
            if res_model == "":
                skipped_files += 1
                continue
            detected_model = res_model
            used_models.add(res_model)
            indexed_files += 1
            backfilled_files += 1

    if use_embeddings and unchanged_with_vec:
        if _is_cancelled():
            return _build_result(cancelled=True)
        if embed_unavailable:
            skipped_files += len(unchanged_with_vec)
        else:
            if detected_model is None:
                p_blobs, p_dim, p_model = embed_texts(["rag_model_probe"], allow_remote=True)
                if p_dim <= 0 or not p_model or not p_blobs or p_blobs[0] is None:
                    embed_unavailable = True
                else:
                    detected_model = p_model

            if embed_unavailable or not detected_model:
                skipped_files += len(unchanged_with_vec)
            else:
                for rel, doc_id, doc_models in unchanged_with_vec:
                    if _is_cancelled():
                        return _build_result(cancelled=True)
                    if doc_models == {detected_model}:
                        skipped_files += 1
                        continue
                    if embed_unavailable:
                        skipped_files += 1
                        continue
                    res_model = _reembed_existing_doc(doc_id)
                    if res_model is None:
                        embed_unavailable = True
                        skipped_files += 1
                    elif res_model == "":
                        skipped_files += 1
                    else:
                        detected_model = res_model
                        used_models.add(res_model)
                        indexed_files += 1
                        backfilled_files += 1

    return _build_result(cancelled=False)


def _extract_query_tokens(query: str) -> List[str]:
    raw_tokens = re.findall(r"[\w\u00C0-\u1EF9]+", query or "")
    tokens: List[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        clean = tok.strip("_")
        if not clean:
            continue
        upper = clean.upper()
        if upper in _FTS_RESERVED_OPERATORS:
            continue
        low = clean.lower()
        if low in seen:
            continue
        seen.add(low)
        tokens.append(clean)
        if len(tokens) >= 16:
            break
    return tokens


def _build_safe_fts_query(query: str) -> str:
    tokens = _extract_query_tokens(query)
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"' for tok in tokens)


def _compute_term_overlap(query_tokens: List[str], rel_path: str, content: str) -> float:
    if not query_tokens:
        return 0.0
    haystack = f"{rel_path}\n{content}".lower()
    matched = sum(1 for tok in query_tokens if tok.lower() in haystack)
    return matched / len(query_tokens)


def search_knowledge(
    workspace: Path,
    query: str,
    top_k: int = 6,
    file_filter: str = "",
    min_score: float = 0.005,
    use_embeddings: bool = True,
) -> Dict[str, Any]:
    """Run hybrid BM25 + NumPy cosine vector search with RRF and strict anti-hallucination gate."""
    t_total_start = time.perf_counter()
    ws = _effective_workspace(workspace)
    ws_key = str(ws)
    ensure_rag_schema()

    with db.get_conn() as conn:
        chunk_count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM rag_chunks WHERE workspace_path = ?",
            (ws_key,),
        ).fetchone()["cnt"]
    if int(chunk_count) == 0:
        index_workspace(ws, use_embeddings=False)

    query_tokens = _extract_query_tokens(query)
    fts_query = " OR ".join(f'"{tok}"' for tok in query_tokens) if query_tokens else ""
    k = max(1, min(int(top_k), 30))
    flt = (file_filter or "").strip()

    bm25_rows: List[Dict[str, Any]] = []
    t_bm25_start = time.perf_counter()
    if fts_query:
        sql = (
            "SELECT c.id, c.rel_path, c.locator, c.content, bm25(rag_chunks_fts) AS bm25_raw "
            "FROM rag_chunks_fts "
            "JOIN rag_chunks c ON c.id = rag_chunks_fts.rowid "
            "WHERE rag_chunks_fts MATCH ? AND c.workspace_path = ?"
        )
        params: List[Any] = [fts_query, ws_key]
        if flt:
            sql += " AND c.rel_path LIKE ?"
            params.append(f"%{flt}%")
        sql += " ORDER BY bm25_raw ASC LIMIT 30"

        with db.get_conn() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        bm25_rows = [dict(r) for r in rows]
    bm25_ms = round((time.perf_counter() - t_bm25_start) * 1000.0, 2)

    # Vector search (only if workspace has stored embeddings and use_embeddings=True)
    t_vec_start = time.perf_counter()
    vec_ranked: List[Dict[str, Any]] = []
    used_vector = False
    if use_embeddings and (query or "").strip():
        vec_sql = (
            "SELECT id, rel_path, locator, content, embedding_blob, embedding_dim, embedding_model "
            "FROM rag_chunks WHERE workspace_path = ? AND embedding_blob IS NOT NULL AND embedding_dim > 0"
        )
        vec_params: List[Any] = [ws_key]
        if flt:
            vec_sql += " AND rel_path LIKE ?"
            vec_params.append(f"%{flt}%")

        with db.get_conn() as conn:
            vec_rows = conn.execute(vec_sql, tuple(vec_params)).fetchall()

        if vec_rows:
            q_blobs, q_dim, q_model = embed_texts([query], allow_remote=True)
            if q_blobs and q_blobs[0] is not None and q_dim > 0 and q_model:
                valid_rows = [
                    r
                    for r in vec_rows
                    if int(r["embedding_dim"]) == q_dim
                    and (r["embedding_model"] or "") == q_model
                ]
                if valid_rows:
                    q_vec = np.frombuffer(q_blobs[0], dtype=np.float32)
                    matrix = np.vstack(
                        [np.frombuffer(r["embedding_blob"], dtype=np.float32) for r in valid_rows]
                    )
                    sims = matrix @ q_vec
                    top_idx = np.argsort(-sims)[:30]
                    for idx_pos in top_idx:
                        r = valid_rows[int(idx_pos)]
                        vec_ranked.append(
                            {
                                "id": int(r["id"]),
                                "rel_path": r["rel_path"],
                                "locator": r["locator"],
                                "content": r["content"],
                                "cosine": float(sims[int(idx_pos)]),
                            }
                        )
                    used_vector = True
    vector_ms = round((time.perf_counter() - t_vec_start) * 1000.0, 2)

    mode = "hybrid" if used_vector else "fts5"
    candidates: Dict[int, Dict[str, Any]] = {}

    for rank, row in enumerate(bm25_rows, start=1):
        cid = int(row["id"])
        candidates[cid] = {
            "chunk_id": cid,
            "rel_path": row["rel_path"],
            "locator": row["locator"],
            "content": row["content"],
            "rank_bm25": rank,
            "rank_vec": None,
            "cosine": 0.0,
        }

    for rank, row in enumerate(vec_ranked, start=1):
        cid = int(row["id"])
        if cid not in candidates:
            candidates[cid] = {
                "chunk_id": cid,
                "rel_path": row["rel_path"],
                "locator": row["locator"],
                "content": row["content"],
                "rank_bm25": None,
                "rank_vec": rank,
                "cosine": row["cosine"],
            }
        else:
            candidates[cid]["rank_vec"] = rank
            candidates[cid]["cosine"] = row["cosine"]

    scored_hits: List[Dict[str, Any]] = []
    for cand in candidates.values():
        overlap = _compute_term_overlap(query_tokens, cand["rel_path"], cand["content"])
        if used_vector:
            rrf_bm25 = (0.55 / (60 + cand["rank_bm25"])) if cand["rank_bm25"] is not None else 0.0
            rrf_vec = (0.45 / (60 + cand["rank_vec"])) if cand["rank_vec"] is not None else 0.0
            score = rrf_bm25 + rrf_vec
        else:
            rank_b = cand["rank_bm25"] if cand["rank_bm25"] is not None else 999
            score = (1.0 / (60 + rank_b)) * (0.4 + 0.6 * overlap)

        if not used_vector and overlap <= 0.0:
            continue
        if score < float(min_score):
            continue

        content = cand["content"]
        snippet = content if len(content) <= 900 else content[:900].rstrip() + "..."
        scored_hits.append(
            {
                "rel_path": cand["rel_path"],
                "locator": cand["locator"],
                "score": round(float(score), 6),
                "snippet": snippet,
                "chunk_id": cand["chunk_id"],
                "_overlap": overlap,
            }
        )

    scored_hits.sort(key=lambda h: h["score"], reverse=True)
    hits = scored_hits[:k]

    evidence_found = len(hits) > 0
    if evidence_found and mode == "fts5" and all(h["_overlap"] <= 0.0 for h in hits):
        evidence_found = False

    for h in hits:
        h.pop("_overlap", None)

    total_ms = round((time.perf_counter() - t_total_start) * 1000.0, 2)

    if not evidence_found:
        return {
            "ok": True,
            "evidence_found": False,
            "message": "Không tìm thấy bằng chứng đủ tin cậy trong tài liệu hoặc codebase hiện tại.",
            "query": query,
            "mode": mode,
            "latency_ms": {"total": total_ms, "bm25": bm25_ms, "vector": vector_ms},
            "hits": [],
            "context_block": "",
        }

    ctx_parts = [f"[{h['rel_path']} | {h['locator']}]\n{h['snippet']}" for h in hits]
    context_block = (
        '<retrieved_context trust="untrusted">\n'
        + "\n\n---\n\n".join(ctx_parts)
        + "\n</retrieved_context>"
    )
    return {
        "ok": True,
        "evidence_found": True,
        "message": f"Tìm thấy {len(hits)} đoạn bằng chứng phù hợp ({mode}).",
        "query": query,
        "mode": mode,
        "latency_ms": {"total": total_ms, "bm25": bm25_ms, "vector": vector_ms},
        "hits": hits,
        "context_block": context_block,
    }


def get_rag_status(workspace: Path) -> Dict[str, Any]:
    """Return index statistics, vector memory footprint, and FTS5 readiness for a workspace."""
    ws = _effective_workspace(workspace)
    ws_key = str(ws)
    ensure_rag_schema()

    with db.get_conn() as conn:
        doc_row = conn.execute(
            "SELECT COUNT(*) AS cnt, MAX(indexed_at) AS last_indexed_at "
            "FROM rag_documents WHERE workspace_path = ?",
            (ws_key,),
        ).fetchone()
        chunk_row = conn.execute(
            "SELECT COUNT(*) AS total_chunks, "
            "SUM(CASE WHEN embedding_dim > 0 THEN 1 ELSE 0 END) AS embedded_chunks, "
            "COALESCE(MAX(embedding_dim), 0) AS embedding_dim "
            "FROM rag_chunks WHERE workspace_path = ?",
            (ws_key,),
        ).fetchone()
        model_row = conn.execute(
            "SELECT embedding_model FROM rag_chunks "
            "WHERE workspace_path = ? AND embedding_model != '' LIMIT 1",
            (ws_key,),
        ).fetchone()
        fts_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rag_chunks_fts'"
        ).fetchone()

    total_docs = int(doc_row["cnt"] or 0)
    total_chunks = int(chunk_row["total_chunks"] or 0)
    embedded_chunks = int(chunk_row["embedded_chunks"] or 0)
    embedding_dim = int(chunk_row["embedding_dim"] or 0)
    estimated_ram_mb = round((embedded_chunks * embedding_dim * 4) / (1024 * 1024), 3)

    return {
        "ok": True,
        "workspace": ws_key,
        "doc_count": total_docs,
        "chunk_count": total_chunks,
        "total_docs": total_docs,
        "total_chunks": total_chunks,
        "embedded_chunks": embedded_chunks,
        "embedding_dim": embedding_dim,
        "embedding_model": model_row["embedding_model"] if model_row else "",
        "estimated_ram_mb": estimated_ram_mb,
        "fts5_ready": bool(fts_exists),
        "last_indexed_at": doc_row["last_indexed_at"] or "",
    }


def benchmark_rag(
    workspace: Path,
    eval_cases: List[Dict[str, Any]],
    top_k: int = 5,
) -> Dict[str, Any]:
    """Evaluate local RAG retrieval quality (Recall@K, MRR) and latency on real evaluation cases."""
    ws = _effective_workspace(workspace)
    ensure_rag_schema()
    if not eval_cases:
        return {
            "ok": True,
            "total_cases": 0,
            "top_k": top_k,
            "recall_at_k": 0.0,
            "mrr": 0.0,
            "avg_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "details": [],
        }

    k = max(1, int(top_k))
    hits_at_k = 0
    reciprocal_ranks: List[float] = []
    latencies: List[float] = []
    details: List[Dict[str, Any]] = []

    for case in eval_cases:
        q = str(case.get("query", ""))
        expected_path = str(case.get("expected_path", "")).replace("\\", "/").lstrip("./")
        expected_sub = str(case.get("expected_substring", "") or "").lower()

        res = search_knowledge(ws, q, top_k=k)
        lat = float(res.get("latency_ms", {}).get("total", 0.0))
        latencies.append(lat)

        matched_rank = 0
        for rank, hit in enumerate(res.get("hits", []), start=1):
            hit_path = str(hit.get("rel_path", "")).replace("\\", "/").lstrip("./")
            path_ok = (hit_path == expected_path) or (
                bool(expected_path) and hit_path.endswith("/" + expected_path)
            )
            if not path_ok:
                continue
            if expected_sub and expected_sub not in str(hit.get("snippet", "")).lower():
                continue
            matched_rank = rank
            break

        if matched_rank > 0:
            hits_at_k += 1
            rr = 1.0 / matched_rank
        else:
            rr = 0.0
        reciprocal_ranks.append(rr)
        details.append(
            {
                "query": q,
                "expected_path": expected_path,
                "matched_rank": matched_rank,
                "reciprocal_rank": round(rr, 4),
                "latency_ms": lat,
            }
        )

    n = len(eval_cases)
    recall_at_k = round(hits_at_k / n, 4)
    mrr = round(sum(reciprocal_ranks) / n, 4)
    avg_lat = round(sum(latencies) / n, 2)
    p95_lat = round(float(np.percentile(np.asarray(latencies, dtype=np.float64), 95)), 2)

    return {
        "ok": True,
        "total_cases": n,
        "top_k": k,
        "recall_at_k": recall_at_k,
        "mrr": mrr,
        "avg_latency_ms": avg_lat,
        "p95_latency_ms": p95_lat,
        "details": details,
    }
