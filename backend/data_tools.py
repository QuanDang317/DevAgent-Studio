import asyncio
import inspect
import json
import math
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime, time as dt_time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import duckdb
import openpyxl
import pandas as pd

from backend.security import build_sanitized_subprocess_env
from backend.test_runner import (
    _assign_pid_to_job,
    _close_job_object,
    create_windows_job_object,
)
from backend.tools import (
    _effective_workspace,
    _get_file_lock,
    _infer_file_type,
    _is_symlink_or_junction,
    _resolve_safe_path,
    kill_process_tree,
)

os.environ.setdefault("MPLBACKEND", "Agg")

_MAX_DATASET_FILE_BYTES = 500 * 1024 * 1024  # 500 MB
_MAX_PROFILE_COLUMNS = 60
_MAX_EXCEL_ROWS = 200_000
_MAX_SQL_EXPORT_ROWS = 500_000
_MAX_GENERATED_ARTIFACTS = 20

_SUPPORTED_DATASET_EXTS = {".csv", ".tsv", ".xlsx", ".xlsm", ".parquet", ".json", ".jsonl"}
_SUPPORTED_EXPORT_EXTS = {".csv", ".xlsx", ".parquet", ".json"}
_ARTIFACT_EXTS = {
    ".png",
    ".svg",
    ".jpg",
    ".jpeg",
    ".webp",
    ".csv",
    ".xlsx",
    ".parquet",
    ".html",
    ".pdf",
    ".json",
}
_SNAPSHOT_IGNORE_DIRS = {".git", ".venv", "node_modules", ".crew-worktrees", "__pycache__"}

_ALLOWED_SQL_START_RE = re.compile(
    r"^(?:SELECT|WITH|DESCRIBE|SUMMARIZE|SHOW|EXPLAIN)\b",
    re.IGNORECASE,
)
_FORBIDDEN_SQL_KEYWORDS_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|COPY|ATTACH|DETACH|"
    r"INSTALL|LOAD|PRAGMA|CALL|SET|EXPORT|IMPORT)\b",
    re.IGNORECASE,
)
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_TABLE_ALIASES = {
    "data",
    "select",
    "from",
    "where",
    "table",
    "view",
    "with",
    "group",
    "order",
    "limit",
    "join",
    "as",
}


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _to_json_safe(value: Any, max_str_len: Optional[int] = None) -> Any:
    """Convert numpy/pandas/duckdb/datetime values into strictly JSON-serializable primitives."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, str):
        if max_str_len is not None and len(value) > max_str_len:
            return value[:max_str_len] + "..."
        return value
    if isinstance(value, Decimal):
        if value.is_nan() or value.is_infinite():
            return None
        return float(value)
    if isinstance(value, (datetime, date, dt_time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        decoded = bytes(value).decode("utf-8", errors="replace")
        if max_str_len is not None and len(decoded) > max_str_len:
            return decoded[:max_str_len] + "..."
        return decoded
    if isinstance(value, dict):
        return {str(k): _to_json_safe(v, max_str_len=max_str_len) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_safe(item, max_str_len=max_str_len) for item in value]

    # Handle numpy arrays / scalars and pandas NA/NaT safely
    if hasattr(value, "tolist") and not isinstance(value, (str, bytes)):
        try:
            converted = value.tolist()
            if converted is not value:
                return _to_json_safe(converted, max_str_len=max_str_len)
        except Exception:
            pass

    if hasattr(value, "item"):
        try:
            return _to_json_safe(value.item(), max_str_len=max_str_len)
        except Exception:
            pass

    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    text = str(value)
    if max_str_len is not None and len(text) > max_str_len:
        return text[:max_str_len] + "..."
    return text


def _is_numeric_duckdb_type(dtype_str: str) -> bool:
    upper = (dtype_str or "").upper()
    return any(
        tok in upper
        for tok in ("INT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL", "HUGEINT")
    )


def _is_text_duckdb_type(dtype_str: str) -> bool:
    upper = (dtype_str or "").upper()
    return any(tok in upper for tok in ("CHAR", "TEXT", "STRING", "VARCHAR"))


def _parse_optional_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return round(num, 6)


def _parse_stat_bound(val: Any, dtype_str: str) -> Any:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    upper = (dtype_str or "").upper()
    if _is_numeric_duckdb_type(upper):
        if "INT" in upper:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
        num = _parse_optional_float(val)
        if num is not None:
            return num
    return _to_json_safe(val, max_str_len=160)


def _read_excel_sheet_names(target: Path) -> List[str]:
    wb = openpyxl.load_workbook(target, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _choose_excel_sheet(target: Path, requested_sheet: str) -> Tuple[List[str], str]:
    sheets = _read_excel_sheet_names(target)
    if not sheets:
        raise ValueError("File Excel không chứa sheet nào.")
    cleaned = (requested_sheet or "").strip()
    if cleaned:
        if cleaned not in sheets:
            raise ValueError(
                f"Không tìm thấy sheet '{cleaned}'. Các sheet hiện có: {', '.join(sheets)}"
            )
        return sheets, cleaned
    return sheets, sheets[0]


def _normalize_df_for_duckdb(df: pd.DataFrame) -> pd.DataFrame:
    """Convert object columns containing nested dicts/lists to JSON strings so DuckDB registration succeeds."""
    if df.empty:
        return df
    out = df.copy()
    for col in out.columns:
        if out[col].dtype == object:
            has_nested = out[col].map(lambda x: isinstance(x, (dict, list, tuple))).any()
            if has_nested:
                out[col] = out[col].map(
                    lambda x: json.dumps(_to_json_safe(x), ensure_ascii=False)
                    if isinstance(x, (dict, list, tuple))
                    else x
                )
    return out


def _read_json_dataframe(target: Path, ext: str) -> pd.DataFrame:
    if ext == ".jsonl":
        return _normalize_df_for_duckdb(pd.read_json(target, lines=True))
    try:
        return _normalize_df_for_duckdb(pd.read_json(target))
    except ValueError:
        try:
            return _normalize_df_for_duckdb(pd.read_json(target, lines=True))
        except ValueError:
            raw = json.loads(target.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, list):
                return _normalize_df_for_duckdb(pd.DataFrame(raw))
            if isinstance(raw, dict):
                return _normalize_df_for_duckdb(pd.DataFrame([raw]))
            raise ValueError("File JSON không phải dạng bảng (array/object/jsonl).")


def _strip_sql_comments_and_literals(sql: str) -> Tuple[str, str]:
    """Return (comment_stripped_sql, comments_and_single_quotes_stripped_sql)."""
    no_comments_parts: List[str] = []
    no_literals_parts: List[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # Line comment -- ...
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            no_comments_parts.append(" ")
            no_literals_parts.append(" ")
            continue

        # Block comment /* ... */
        if ch == "/" and nxt == "*":
            i += 2
            while i < n - 1 and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            no_comments_parts.append(" ")
            no_literals_parts.append(" ")
            continue

        # Single-quoted string literal '...'
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if sql[i] == "'" and i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                if sql[i] == "'":
                    i += 1
                    break
                i += 1
            no_comments_parts.append(sql[start:i])
            no_literals_parts.append("''")
            continue

        no_comments_parts.append(ch)
        no_literals_parts.append(ch)
        i += 1

    return "".join(no_comments_parts).strip(), "".join(no_literals_parts).strip()


def _validate_readonly_duckdb_sql(sql_query: str) -> str:
    if not sql_query or not sql_query.strip():
        raise ValueError("Câu truy vấn SQL không được để trống.")

    comment_stripped, literal_stripped = _strip_sql_comments_and_literals(sql_query)
    normalized = comment_stripped.rstrip(";").strip()
    literal_norm = literal_stripped.rstrip(";").strip()

    if not normalized or not literal_norm:
        raise ValueError("Câu truy vấn SQL không được để trống.")

    if ";" in literal_norm:
        raise ValueError(
            "Chỉ cho phép thực thi một câu lệnh SQL duy nhất (không chứa dấu ';' ở giữa)."
        )

    if not _ALLOWED_SQL_START_RE.match(literal_norm):
        raise ValueError(
            "Chỉ cho phép câu lệnh đọc dữ liệu (SELECT, WITH, DESCRIBE, SUMMARIZE, SHOW, EXPLAIN)."
        )

    forbidden_match = _FORBIDDEN_SQL_KEYWORDS_RE.search(literal_norm)
    if forbidden_match:
        raise ValueError(
            f"Từ khóa SQL bị chặn vì lý do an toàn chỉ-đọc: '{forbidden_match.group(0).upper()}'."
        )

    return normalized


def _format_markdown_table(columns: List[str], rows: List[Dict[str, Any]], max_rows: int = 30) -> str:
    if not columns:
        return ""

    def _cell(val: Any) -> str:
        if val is None:
            return ""
        text = str(val).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("|", "\\|")
        if len(text) > 120:
            text = text[:117] + "..."
        return text

    header = "| " + " | ".join(_cell(c) for c in columns) + " |"
    sep = "| " + " | ".join("---" for _ in columns) + " |"
    lines = [header, sep]
    for row in rows[:max_rows]:
        lines.append("| " + " | ".join(_cell(row.get(c)) for c in columns) + " |")
    return "\n".join(lines)


def _atomic_export_dataframe(
    df: pd.DataFrame,
    export_rel_path: str,
    ws: Path,
) -> Dict[str, Any]:
    export_target = _resolve_safe_path(export_rel_path, workspace_override=ws)
    ext = export_target.suffix.lower()
    if ext not in _SUPPORTED_EXPORT_EXTS:
        raise ValueError(
            f"Định dạng xuất '{ext}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(_SUPPORTED_EXPORT_EXTS))}"
        )

    with _get_file_lock(export_target, ws):
        export_target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".crew_tmp_",
            suffix=ext,
            dir=str(export_target.parent),
        )
        os.close(fd)
        try:
            if ext == ".csv":
                df.to_csv(tmp_name, index=False, encoding="utf-8")
            elif ext == ".xlsx":
                df.to_excel(tmp_name, index=False, engine="openpyxl")
            elif ext == ".parquet":
                df.to_parquet(tmp_name, index=False)
            elif ext == ".json":
                records = [_to_json_safe(rec) for rec in df.to_dict(orient="records")]
                Path(tmp_name).write_text(
                    json.dumps(records, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            for attempt in range(3):
                try:
                    os.replace(tmp_name, export_target)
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

        stat = export_target.stat()
        return {
            "filename": export_target.name,
            "path": export_target.relative_to(ws).as_posix(),
            "size_bytes": stat.st_size,
            "file_type": _infer_file_type(export_target.name),
            "updated_at": stat.st_mtime,
        }


def profile_dataset(
    rel_path: str,
    sample_rows: int = 5,
    sheet_name: str = "",
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Profile CSV/TSV/Excel/Parquet/JSON/JSONL datasets safely without flooding LLM context."""
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(rel_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy file: {rel_path}")

    ext = target.suffix.lower()
    if ext not in _SUPPORTED_DATASET_EXTS:
        raise ValueError(
            f"Định dạng '{ext}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(_SUPPORTED_DATASET_EXTS))}"
        )

    stat = target.stat()
    if stat.st_size > _MAX_DATASET_FILE_BYTES:
        raise ValueError(
            f"File dữ liệu vượt quá giới hạn 500MB ({stat.st_size:,} bytes)."
        )

    n_sample = min(max(int(sample_rows), 1), 10)
    rel = target.relative_to(ws).as_posix()
    sheets: List[str] = []
    active_sheet = ""

    con = duckdb.connect(":memory:")
    try:
        con.execute("SET threads = 4;")
        con.execute("SET memory_limit = '1GB';")

        with _get_file_lock(target, ws):
            if ext == ".csv":
                con.read_csv(str(target)).create_view("_ds")
            elif ext == ".tsv":
                con.read_csv(str(target), delimiter="\t").create_view("_ds")
            elif ext == ".parquet":
                con.read_parquet(str(target)).create_view("_ds")
            elif ext in {".xlsx", ".xlsm"}:
                sheets, active_sheet = _choose_excel_sheet(target, sheet_name)
                df = pd.read_excel(
                    target,
                    sheet_name=active_sheet,
                    engine="openpyxl",
                    nrows=_MAX_EXCEL_ROWS,
                )
                df = _normalize_df_for_duckdb(df)
                con.register("_ds_df", df)
                con.execute("CREATE TEMP VIEW _ds AS SELECT * FROM _ds_df")
            elif ext in {".json", ".jsonl"}:
                df = _read_json_dataframe(target, ext)
                con.register("_ds_df", df)
                con.execute("CREATE TEMP VIEW _ds AS SELECT * FROM _ds_df")

            desc_rows = con.execute("DESCRIBE SELECT * FROM _ds").fetchall()
            all_col_names = [str(r[0]) for r in desc_rows]
            all_col_types = {str(r[0]): str(r[1]) for r in desc_rows}
            total_columns = len(all_col_names)
            columns_truncated = total_columns > _MAX_PROFILE_COLUMNS
            selected_cols = all_col_names[:_MAX_PROFILE_COLUMNS]

            row_count_res = con.execute("SELECT COUNT(*) FROM _ds").fetchone()
            row_count = int(row_count_res[0]) if row_count_res else 0

            summarize_map: Dict[str, Dict[str, Any]] = {}
            null_counts: Dict[str, int] = {c: 0 for c in selected_cols}
            top_values_map: Dict[str, List[Dict[str, Any]]] = {}

            if selected_cols and row_count > 0:
                proj_sql = ", ".join(_quote_ident(c) for c in selected_cols)
                sum_df = con.execute(f"SUMMARIZE SELECT {proj_sql} FROM _ds").fetchdf()
                for rec in sum_df.to_dict(orient="records"):
                    cname = str(rec.get("column_name", ""))
                    summarize_map[cname] = rec

                # Compute exact null counts for all selected columns in a single scan
                null_exprs = ", ".join(
                    f"(COUNT(*) - COUNT({_quote_ident(c)})) AS {_quote_ident(f'__null_{idx}')}"
                    for idx, c in enumerate(selected_cols)
                )
                null_row = con.execute(f"SELECT {null_exprs} FROM _ds").fetchone()
                if null_row is not None:
                    for idx, c in enumerate(selected_cols):
                        null_counts[c] = int(null_row[idx] or 0)

                # Top 3 values for text columns
                for c in selected_cols:
                    ctype = all_col_types.get(c, "")
                    if _is_text_duckdb_type(ctype):
                        qc = _quote_ident(c)
                        top_rows = con.execute(
                            f"SELECT CAST({qc} AS VARCHAR) AS val, COUNT(*) AS cnt "
                            f"FROM _ds WHERE {qc} IS NOT NULL "
                            f"GROUP BY 1 ORDER BY cnt DESC, val ASC LIMIT 3"
                        ).fetchall()
                        top_values_map[c] = [
                            {
                                "value": _to_json_safe(r[0], max_str_len=160),
                                "count": int(r[1]),
                            }
                            for r in top_rows
                        ]

            columns_out: List[Dict[str, Any]] = []
            for c in selected_cols:
                ctype = all_col_types.get(c, "UNKNOWN")
                srec = summarize_map.get(c, {})
                ncount = null_counts.get(c, 0)
                npct = round((ncount / row_count) * 100.0, 2) if row_count > 0 else 0.0
                approx_unique = srec.get("approx_unique")
                unique_count = int(approx_unique) if approx_unique is not None and not pd.isna(approx_unique) else 0
                is_num = _is_numeric_duckdb_type(ctype)

                columns_out.append(
                    {
                        "name": c,
                        "dtype": ctype,
                        "null_count": ncount,
                        "null_pct": npct,
                        "unique_count": unique_count,
                        "min": _parse_stat_bound(srec.get("min"), ctype) if row_count > 0 else None,
                        "max": _parse_stat_bound(srec.get("max"), ctype) if row_count > 0 else None,
                        "mean": _parse_optional_float(srec.get("avg")) if (row_count > 0 and is_num) else None,
                        "median": _parse_optional_float(srec.get("q50")) if (row_count > 0 and is_num) else None,
                        "top_values": top_values_map.get(c, []),
                    }
                )

            sample_out: List[Dict[str, Any]] = []
            if selected_cols and row_count > 0:
                proj_sql = ", ".join(_quote_ident(c) for c in selected_cols)
                sample_df = con.execute(f"SELECT {proj_sql} FROM _ds LIMIT {n_sample}").fetchdf()
                sample_out = [
                    {str(k): _to_json_safe(v, max_str_len=240) for k, v in rec.items()}
                    for rec in sample_df.to_dict(orient="records")
                ]

        return {
            "ok": True,
            "path": rel,
            "format": ext.lstrip("."),
            "file_size_bytes": stat.st_size,
            "sheets": sheets,
            "active_sheet": active_sheet,
            "row_count": row_count,
            "column_count": total_columns,
            "columns_truncated": columns_truncated,
            "columns": columns_out,
            "sample_rows": sample_out,
        }
    finally:
        con.close()


def _load_dataset_into_duckdb(
    con: duckdb.DuckDBPyConnection,
    target: Path,
    sheet_name: str,
) -> str:
    """Load supported dataset into table `data` (and stem alias if valid), returning excel engine used."""
    ext = target.suffix.lower()
    if ext not in _SUPPORTED_DATASET_EXTS:
        raise ValueError(
            f"Định dạng '{ext}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(_SUPPORTED_DATASET_EXTS))}"
        )

    excel_engine_used = ""
    if ext == ".csv":
        con.read_csv(str(target)).to_table("data")
    elif ext == ".tsv":
        con.read_csv(str(target), delimiter="\t").to_table("data")
    elif ext == ".parquet":
        con.read_parquet(str(target)).to_table("data")
    elif ext in {".json", ".jsonl"}:
        try:
            con.read_json(str(target)).to_table("data")
        except Exception:
            df = _read_json_dataframe(target, ext)
            con.register("_json_df", df)
            con.execute("CREATE TABLE data AS SELECT * FROM _json_df")
    elif ext in {".xlsx", ".xlsm"}:
        _, chosen_sheet = _choose_excel_sheet(target, sheet_name)
        loaded_via_duckdb = False
        try:
            con.execute("SET autoinstall_known_extensions = false;")
            con.execute("SET autoload_known_extensions = false;")
            con.execute("LOAD excel;")
            if chosen_sheet:
                excel_df = con.execute(
                    "SELECT * FROM read_xlsx(?, sheet=?)",
                    [str(target), chosen_sheet],
                ).fetchdf()
            else:
                excel_df = con.execute("SELECT * FROM read_xlsx(?)", [str(target)]).fetchdf()
            con.register("_duck_excel_df", excel_df)
            con.execute("CREATE TABLE data AS SELECT * FROM _duck_excel_df")
            excel_engine_used = "duckdb_read_xlsx"
            loaded_via_duckdb = True
        except Exception:
            loaded_via_duckdb = False

        if not loaded_via_duckdb:
            df = pd.read_excel(
                target,
                sheet_name=chosen_sheet,
                engine="openpyxl",
                nrows=_MAX_EXCEL_ROWS,
            )
            df = _normalize_df_for_duckdb(df)
            con.register("_excel_df", df)
            con.execute("CREATE TABLE data AS SELECT * FROM _excel_df")
            excel_engine_used = "openpyxl_fallback"

    stem = target.stem
    if _SQL_IDENT_RE.match(stem) and stem.lower() not in _RESERVED_TABLE_ALIASES:
        con.execute(f"CREATE VIEW {_quote_ident(stem)} AS SELECT * FROM data")

    return excel_engine_used


def query_dataset_sql(
    sql_query: str,
    dataset_path: str = "",
    sheet_name: str = "",
    export_rel_path: str = "",
    max_rows: int = 100,
    workspace_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Execute a strictly read-only DuckDB SQL query against a workspace dataset with external access locked."""
    normalized_sql = _validate_readonly_duckdb_sql(sql_query)
    ws = _effective_workspace(workspace_override)
    limit = min(max(int(max_rows), 1), 500)

    target: Optional[Path] = None
    if dataset_path and dataset_path.strip():
        target = _resolve_safe_path(dataset_path.strip(), workspace_override=ws)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"Không tìm thấy file: {dataset_path}")
        if target.stat().st_size > _MAX_DATASET_FILE_BYTES:
            raise ValueError(
                f"File dữ liệu vượt quá giới hạn 500MB ({target.stat().st_size:,} bytes)."
            )

    if export_rel_path and export_rel_path.strip():
        # Validate export path early before running expensive query
        export_check = _resolve_safe_path(export_rel_path.strip(), workspace_override=ws)
        if export_check.suffix.lower() not in _SUPPORTED_EXPORT_EXTS:
            raise ValueError(
                f"Định dạng xuất '{export_check.suffix}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(_SUPPORTED_EXPORT_EXTS))}"
            )

    t0 = time.monotonic()
    con = duckdb.connect(":memory:")
    excel_engine_used = ""
    try:
        con.execute("SET threads = 4;")
        con.execute("SET memory_limit = '1GB';")

        if target is not None:
            with _get_file_lock(target, ws):
                excel_engine_used = _load_dataset_into_duckdb(con, target, sheet_name)

        # Lock external file/network access before running user/agent SQL
        con.execute("SET enable_external_access = false;")

        try:
            cur = con.execute(normalized_sql)
        except duckdb.PermissionException as exc:
            raise ValueError(
                f"Truy vấn bị chặn do khóa quyền truy cập tài nguyên bên ngoài: {exc}"
            ) from exc

        columns = [str(desc[0]) for desc in (cur.description or [])]
        exported_artifact: Optional[Dict[str, Any]] = None

        if export_rel_path and export_rel_path.strip():
            fetched_all = cur.fetchmany(_MAX_SQL_EXPORT_ROWS + 1)
            if len(fetched_all) > _MAX_SQL_EXPORT_ROWS:
                raise ValueError(
                    f"Kết quả xuất vượt quá giới hạn {_MAX_SQL_EXPORT_ROWS:,} dòng."
                )
            total_matched = len(fetched_all)
            truncated = total_matched > limit
            df_export = pd.DataFrame.from_records(fetched_all, columns=columns)
            exported_artifact = _atomic_export_dataframe(
                df_export,
                export_rel_path.strip(),
                ws,
            )
            display_tuples = fetched_all[:limit]
        else:
            fetched = cur.fetchmany(limit + 1)
            truncated = len(fetched) > limit
            display_tuples = fetched[:limit]
            total_matched = len(display_tuples)
            if truncated:
                if re.match(r"^(?:SELECT|WITH)\b", normalized_sql, re.IGNORECASE):
                    try:
                        cnt_row = con.execute(
                            f"SELECT COUNT(*) FROM ({normalized_sql}) AS _q_cnt"
                        ).fetchone()
                        if cnt_row is not None:
                            total_matched = int(cnt_row[0])
                    except Exception:
                        total_matched = len(display_tuples)
                else:
                    total_matched = len(display_tuples)

        rows: List[Dict[str, Any]] = [
            {col: _to_json_safe(val) for col, val in zip(columns, row)}
            for row in display_tuples
        ]
        markdown_table = _format_markdown_table(columns, rows, max_rows=30)
        elapsed_ms = int((time.monotonic() - t0) * 1000)

        return {
            "ok": True,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "total_matched": total_matched,
            "truncated": truncated,
            "markdown_table": markdown_table,
            "excel_engine_used": excel_engine_used,
            "exported_artifact": exported_artifact,
            "elapsed_ms": elapsed_ms,
        }
    finally:
        con.close()


def _snapshot_output_artifacts(ws: Path) -> Dict[str, Tuple[int, int, float, int]]:
    """Snapshot artifact files in workspace: rel_path -> (mtime_ns, size_bytes, mtime_s, size_bytes)."""
    snapshot: Dict[str, Tuple[int, int, float, int]] = {}
    for root, dirs, files in os.walk(ws, followlinks=False):
        dirs[:] = sorted(
            [
                d
                for d in dirs
                if d not in _SNAPSHOT_IGNORE_DIRS
                and not _is_symlink_or_junction(Path(root) / d)
            ]
        )
        rel_root = Path(root).relative_to(ws)
        for fname in sorted(files):
            full = Path(root) / fname
            if full.suffix.lower() not in _ARTIFACT_EXTS:
                continue
            if _is_symlink_or_junction(full):
                try:
                    if not full.resolve().is_relative_to(ws):
                        continue
                except OSError:
                    continue
            rel = (rel_root / fname).as_posix() if str(rel_root) != "." else fname
            try:
                st = full.stat()
                snapshot[rel] = (st.st_mtime_ns, st.st_size, st.st_mtime, st.st_size)
            except OSError:
                continue
    return snapshot


async def run_data_script(
    script_path: str,
    timeout: float = 90.0,
    workspace_override: Optional[Path] = None,
    progress_cb: Optional[Callable[[str], Any]] = None,
) -> Dict[str, Any]:
    """Run a workspace Python data/chart script safely in headless Agg mode and collect generated artifacts."""
    ws = _effective_workspace(workspace_override)
    target = _resolve_safe_path(script_path, workspace_override=ws)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"Không tìm thấy script: {script_path}")
    if target.suffix.lower() != ".py":
        raise ValueError("Chỉ cho phép chạy script Python có đuôi .py.")

    rel_script = target.relative_to(ws).as_posix()

    if progress_cb:
        cb_res = progress_cb(f"Đang chạy script dữ liệu {rel_script}...")
        if inspect.isawaitable(cb_res):
            await cb_res

    before_snap = _snapshot_output_artifacts(ws)

    env = build_sanitized_subprocess_env()
    env["MPLBACKEND"] = "Agg"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    run_timeout = min(max(float(timeout), 5.0), 120.0)
    job_handle = create_windows_job_object()
    proc: Optional[asyncio.subprocess.Process] = None
    t0 = time.monotonic()
    timed_out = False

    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(target),
            cwd=str(ws),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _assign_pid_to_job(job_handle, proc.pid)

        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=run_timeout)
        except asyncio.TimeoutError:
            timed_out = True
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            stdout_b, stderr_b = b"", b""
        except asyncio.CancelledError:
            _close_job_object(job_handle)
            job_handle = None
            await kill_process_tree(proc)
            raise
    finally:
        _close_job_object(job_handle)

    duration_ms = int((time.monotonic() - t0) * 1000)
    after_snap = _snapshot_output_artifacts(ws)

    changed_items: List[Tuple[int, str, float, int]] = []
    for rel, (mtime_ns, size_b, mtime_s, _) in after_snap.items():
        prev = before_snap.get(rel)
        if prev is None or (mtime_ns, size_b) != (prev[0], prev[1]):
            changed_items.append((mtime_ns, rel, mtime_s, size_b))

    changed_items.sort(key=lambda item: (-item[0], item[1]))
    generated_artifacts: List[Dict[str, Any]] = []
    for _, rel, mtime_s, size_b in changed_items[:_MAX_GENERATED_ARTIFACTS]:
        fname = Path(rel).name
        generated_artifacts.append(
            {
                "filename": fname,
                "path": rel,
                "size_bytes": size_b,
                "file_type": _infer_file_type(fname),
                "updated_at": mtime_s,
                "summary": f"Generated by {rel_script}",
            }
        )

    if timed_out:
        return {
            "ok": False,
            "script": rel_script,
            "exit_code": -1,
            "duration_ms": duration_ms,
            "stdout": "",
            "stderr": f"Script vượt quá thời gian {run_timeout:.0f}s và đã bị dừng.",
            "generated_artifacts": generated_artifacts,
        }

    assert proc is not None
    exit_code = int(proc.returncode or 0)
    stdout_str = stdout_b.decode("utf-8", errors="replace")
    stderr_str = stderr_b.decode("utf-8", errors="replace")

    return {
        "ok": exit_code == 0,
        "script": rel_script,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "stdout": stdout_str[:6000],
        "stderr": stderr_str[:3000],
        "generated_artifacts": generated_artifacts,
    }
