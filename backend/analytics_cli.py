"""CLI bridge for OpenClaw Skills & external Cron jobs to run Team-Agents ETL, SQL KPI, and Auto-Reports.

Usage examples:
    python -m backend.analytics_cli etl --auto-seed
    python -m backend.analytics_cli kpi --period monthly
    python -m backend.analytics_cli sql --query "SELECT region, COUNT(*) AS cnt FROM customers GROUP BY region"
    python -m backend.analytics_cli report --period weekly --mode offline --formats md,docx
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.config import get_env_value, get_workspace_dir
from backend.data_pipeline import (
    DEFAULT_RAW_DIR,
    DEFAULT_WAREHOUSE_REL,
    compute_kpi_report,
    generate_periodic_report,
    run_etl_pipeline,
)
from backend.tools import _resolve_safe_path

_ALLOWED_SQL_START_RE = re.compile(r"^(?:SELECT|WITH|EXPLAIN)\b", re.IGNORECASE)
_FORBIDDEN_SQL_RE = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b",
    re.IGNORECASE,
)


def execute_readonly_warehouse_sql(
    query: str,
    workspace_override: Optional[Path] = None,
    warehouse_rel: str = DEFAULT_WAREHOUSE_REL,
    max_rows: int = 100,
) -> Dict[str, Any]:
    """Execute a strictly read-only SELECT/WITH SQL query against sales_warehouse.db (SQLite mode=ro)."""
    sql = (query or "").strip().rstrip(";").strip()
    if not sql:
        raise ValueError("Câu truy vấn SQL không được để trống.")
    if ";" in sql:
        raise ValueError("Chỉ cho phép 1 câu lệnh SQL mỗi lần thực thi (không hỗ trợ multi-statement).")
    if not _ALLOWED_SQL_START_RE.match(sql):
        raise ValueError("Chỉ cho phép truy vấn chỉ đọc bắt đầu bằng SELECT, WITH hoặc EXPLAIN.")
    if _FORBIDDEN_SQL_RE.search(sql):
        raise ValueError("Từ chối câu lệnh SQL chứa từ khóa ghi/sửa/xóa hoặc thay đổi schema.")

    ws = (workspace_override or get_workspace_dir()).resolve()
    db_path = _resolve_safe_path(warehouse_rel, workspace_override=ws)
    if not db_path.exists():
        raise FileNotFoundError(
            f"Chưa tìm thấy kho dữ liệu '{warehouse_rel}'. Hãy chạy `etl --auto-seed` trước."
        )

    # Double defense-in-depth: open SQLite strictly in read-only URI mode + query_only PRAGMA
    safe_max_rows = max(1, min(1000, int(max_rows)))
    ro_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON;")
        cur = conn.execute(sql)
        cols = [d[0] for d in (cur.description or [])]
        fetched = cur.fetchmany(safe_max_rows + 1)
        truncated = len(fetched) > safe_max_rows
        rows = [dict(r) for r in fetched[:safe_max_rows]]
        return {
            "ok": True,
            "warehouse_path": db_path.relative_to(ws).as_posix(),
            "columns": cols,
            "row_count": len(rows),
            "truncated": truncated,
            "rows": rows,
        }
    finally:
        conn.close()


def _extract_ground_truth_facts(kpi: Dict[str, Any]) -> Dict[str, Any]:
    """Extract unambiguous, pre-verified business facts directly from SQL KPI outputs."""
    h = kpi.get("headline") or {}
    latest = h.get("latest_period") or {}
    regions = kpi.get("regions") or []
    top_reg = regions[0] if regions else {}
    top_prods = sorted(
        kpi.get("top_products_by_category") or [],
        key=lambda p: float(p.get("net_revenue") or 0.0),
        reverse=True,
    )
    top_prod = top_prods[0] if top_prods else {}
    growth_val = latest.get("growth_pct")
    if growth_val is None:
        growth_dir = "none"
    elif float(growth_val) > 0:
        growth_dir = "up"
    elif float(growth_val) < 0:
        growth_dir = "down"
    else:
        growth_dir = "flat"

    return {
        "period": kpi.get("period", "monthly"),
        "total_net_revenue": float(h.get("total_net_revenue") or 0.0),
        "total_gross_profit": float(h.get("total_gross_profit") or 0.0),
        "gross_margin_pct": float(h.get("gross_margin_pct") or 0.0),
        "overall_aov": float(h.get("overall_aov") or 0.0),
        "cancel_rate_pct": float(h.get("cancel_rate_pct") or 0.0),
        "latest_period_key": str(latest.get("period_key") or ""),
        "latest_net_revenue": float(latest.get("net_revenue") or 0.0),
        "prev_net_revenue": float(latest["prev_revenue"]) if latest.get("prev_revenue") is not None else None,
        "growth_pct": float(growth_val) if growth_val is not None else None,
        "growth_dir": growth_dir,
        "top_region": str(top_reg.get("region") or "N/A"),
        "top_region_revenue": float(top_reg.get("net_revenue") or 0.0),
        "top_region_share_pct": float(top_reg.get("revenue_share_pct") or 0.0),
        "top_product_name": str(top_prod.get("product_name") or "N/A"),
        "top_product_revenue": float(top_prod.get("net_revenue") or 0.0),
        "rejected_rows": int((kpi.get("latest_etl") or {}).get("rejected_rows") or 0),
    }


def _build_deterministic_insight(facts: Dict[str, Any]) -> str:
    if facts["growth_dir"] == "down" and facts["growth_pct"] is not None:
        trend_phrase = f"giảm **{abs(facts['growth_pct']):.2f}%**"
    elif facts["growth_dir"] == "up" and facts["growth_pct"] is not None:
        trend_phrase = f"tăng **{facts['growth_pct']:.2f}%**"
    elif facts["growth_dir"] == "flat":
        trend_phrase = "đi ngang (**0.00%**)"
    else:
        trend_phrase = "chưa có kỳ trước để so sánh"

    latest_part = (
        f" Kỳ gần nhất (`{facts['latest_period_key']}`) đạt **${facts['latest_net_revenue']:,.2f}** "
        f"({trend_phrase} so với kỳ trước)."
        if facts["latest_period_key"]
        else ""
    )
    return (
        f"- **Doanh thu & Lợi nhuận:** Tổng doanh thu thuần toàn giai đoạn đạt **${facts['total_net_revenue']:,.2f}**, "
        f"lợi nhuận gộp **${facts['total_gross_profit']:,.2f}** (biên **{facts['gross_margin_pct']:.2f}%**), "
        f"AOV **${facts['overall_aov']:,.2f}**.{latest_part}\n"
        f"- **Khu vực & Sản phẩm dẫn đầu:** Khu vực **{facts['top_region']}** dẫn đầu với "
        f"**${facts['top_region_revenue']:,.2f}** (**{facts['top_region_share_pct']:.2f}%** tổng doanh thu); "
        f"sản phẩm bán chạy nhất là **{facts['top_product_name']}** (**${facts['top_product_revenue']:,.2f}**).\n"
        f"- **Đề xuất hành động:** Kiểm soát tỷ lệ hủy đơn (**{facts['cancel_rate_pct']:.2f}%**), "
        f"rà soát **{facts['rejected_rows']}** dòng dữ liệu bẩn đã cách ly trong `etl_rejects`, "
        f"và đẩy mạnh doanh số tại các khu vực có tỷ trọng thấp hơn."
    )


def _build_insight_prompt(facts: Dict[str, Any]) -> str:
    if facts["growth_dir"] == "down" and facts["growth_pct"] is not None:
        growth_line = f"GIẢM {abs(facts['growth_pct']):.2f}% (dấu âm, TUYỆT ĐỐI KHÔNG viết 'tăng')"
    elif facts["growth_dir"] == "up" and facts["growth_pct"] is not None:
        growth_line = f"TĂNG {facts['growth_pct']:.2f}% (dấu dương, TUYỆT ĐỐI KHÔNG viết 'giảm')"
    else:
        growth_line = "Không đổi / Chưa có kỳ trước"

    return (
        "Bạn là chuyên gia phân tích dữ liệu kinh doanh. Dưới đây là CÁC SỐ LIỆU CHÂN LÝ ĐÃ TÍNH SẴN TỪ SQL.\n"
        "QUY TẮC BẮT BUỘC: Chép ĐÚNG nguyên văn các con số và chiều TĂNG/GIẢM bên dưới, KHÔNG tự tính toán lại, "
        "KHÔNG nhầm lẫn giữa Tổng toàn giai đoạn và Kỳ gần nhất.\n\n"
        f"- Tổng doanh thu thuần toàn giai đoạn: ${facts['total_net_revenue']:,.2f}\n"
        f"- Tổng lợi nhuận gộp: ${facts['total_gross_profit']:,.2f} (biên lợi nhuận {facts['gross_margin_pct']:.2f}%)\n"
        f"- Doanh thu kỳ gần nhất ({facts['latest_period_key']}): ${facts['latest_net_revenue']:,.2f}\n"
        f"- Biến động kỳ gần nhất so với kỳ trước: {growth_line}\n"
        f"- Khu vực dẫn đầu: {facts['top_region']} — doanh thu ${facts['top_region_revenue']:,.2f}, tỷ trọng {facts['top_region_share_pct']:.2f}%\n"
        f"- Sản phẩm dẫn đầu: {facts['top_product_name']} — doanh thu ${facts['top_product_revenue']:,.2f}\n"
        f"- Tỷ lệ hủy đơn: {facts['cancel_rate_pct']:.2f}% | Số dòng dữ liệu bẩn bị cách ly: {facts['rejected_rows']}\n\n"
        "Hãy viết đúng 3 gạch đầu dòng ngắn gọn bằng tiếng Việt: "
        "(1) Doanh thu & biến động kỳ gần nhất, (2) Khu vực & sản phẩm dẫn đầu, (3) Đề xuất hành động."
    )


_SAME_SENTENCE_CHAR = r"(?:(?![.\n](?:\s|$))[^\n])"


def verify_ai_insight_against_kpi(text: str, kpi: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Deterministic fact-verification guardrail catching sign inversions & hallucinated percentages from small LLMs."""
    issues: List[str] = []
    cleaned = (text or "").strip()
    if not cleaned:
        return False, ["Phản hồi AI rỗng."]

    facts = _extract_ground_truth_facts(kpi)
    lower = cleaned.lower()

    # 1. Check growth direction consistency around the growth percentage (do not break on decimal '.')
    if facts["growth_pct"] is not None and facts["growth_dir"] in ("down", "up"):
        abs_pct_str = f"{abs(facts['growth_pct']):.2f}"
        abs_pct_1 = f"{abs(facts['growth_pct']):.1f}"
        pct_pat = rf"(?:{re.escape(abs_pct_str)}|{re.escape(abs_pct_1)})"
        mentions_growth_num = abs_pct_str in cleaned or abs_pct_1 in cleaned
        if facts["growth_dir"] == "down":
            if re.search(rf"tăng\s+{_SAME_SENTENCE_CHAR}{{0,25}}{pct_pat}", lower):
                issues.append(f"LLM đọc ngược dấu tăng trưởng: SQL là -{abs_pct_str}% (giảm) nhưng AI viết 'tăng'.")
            elif mentions_growth_num and "giảm" not in lower and "-" not in cleaned:
                issues.append(f"LLM nhắc tới {abs_pct_str}% nhưng thiếu từ 'giảm' hoặc dấu '-'.")
        elif facts["growth_dir"] == "up":
            if re.search(rf"(?:giảm\s+{_SAME_SENTENCE_CHAR}{{0,25}}|-\s*){pct_pat}", lower):
                issues.append(f"LLM đọc ngược dấu tăng trưởng: SQL là +{abs_pct_str}% (tăng) nhưng AI viết 'giảm' hoặc dấu '-'.")

    # 2. Check top region share percentage is not fabricated (survives decimal revenue like $179,117.50 before %)
    top_reg_lower = facts["top_region"].lower()
    if top_reg_lower and top_reg_lower != "n/a":
        m_share = re.search(rf"{re.escape(top_reg_lower)}{_SAME_SENTENCE_CHAR}{{0,100}}?(\d+(?:\.\d+)?)\s*%", lower)
        if m_share:
            cited_pct = float(m_share.group(1))
            if abs(cited_pct - facts["top_region_share_pct"]) > 1.0:
                issues.append(
                    f"LLM bịa tỷ trọng khu vực {facts['top_region']}: viết {cited_pct}% trong khi SQL là {facts['top_region_share_pct']:.2f}%."
                )

    # 3. Ensure latest-period revenue is not conflated with total multi-period revenue
    if (
        facts["latest_period_key"]
        and facts["total_net_revenue"] > 0
        and abs(facts["total_net_revenue"] - facts["latest_net_revenue"]) > 100.0
    ):
        total_variants = {
            f"{int(round(facts['total_net_revenue'])):,}",
            str(int(round(facts["total_net_revenue"]))),
            f"{int(facts['total_net_revenue']):,}",
            str(int(facts["total_net_revenue"])),
            f"{facts['total_net_revenue']:,.2f}",
            f"{facts['total_net_revenue']:,.1f}",
        }
        total_alt = "|".join(re.escape(v) for v in sorted(total_variants, key=len, reverse=True))
        if re.search(rf"(?:tháng này|kỳ này|kỳ gần nhất){_SAME_SENTENCE_CHAR}{{0,60}}(?:{total_alt})", lower):
            issues.append("LLM nhầm tổng doanh thu toàn giai đoạn thành doanh thu của riêng kỳ gần nhất.")

    return len(issues) == 0, issues


def generate_ai_executive_insight(
    kpi: Dict[str, Any],
    mode: str = "offline",
    ollama_model: str = "qwen2.5:3b",
    timeout_seconds: float = 90.0,
) -> Tuple[str, str, Dict[str, Any]]:
    """Generate a fact-verified Vietnamese insight (Ollama Offline-first -> optional Hybrid -> Verified Deterministic Fallback)."""
    facts = _extract_ground_truth_facts(kpi)
    prompt = _build_insight_prompt(facts)
    ollama_base = get_env_value("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").rstrip("/")
    mode_clean = (mode or "offline").strip().lower()
    verification_log: Dict[str, Any] = {"passed": False, "issues": [], "fallback_used": False}

    def _try_call_llm(url: str, headers: Dict[str, str], model_name: str, read_timeout: float) -> Optional[str]:
        try:
            with httpx.Client(timeout=httpx.Timeout(read_timeout, connect=5.0)) as client:
                resp = client.post(
                    url,
                    headers=headers,
                    json={
                        "model": model_name,
                        "messages": [
                            {"role": "system", "content": "Trả lời ngắn gọn, tuyệt đối trung thực theo số liệu chân lý bằng tiếng Việt."},
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.0,
                    },
                )
                if resp.status_code == 200:
                    return (
                        ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    ).strip() or None
        except Exception:
            return None
        return None

    # 1. Always try local Ollama first (100% Offline-first)
    local_text = _try_call_llm(
        f"{ollama_base}/chat/completions",
        {"Content-Type": "application/json"},
        ollama_model,
        timeout_seconds,
    )
    if local_text:
        ok, issues = verify_ai_insight_against_kpi(local_text, kpi)
        if ok:
            return local_text, f"ollama/{ollama_model}", {"passed": True, "issues": [], "fallback_used": False}
        verification_log = {"passed": False, "issues": issues, "fallback_used": True, "rejected_provider": f"ollama/{ollama_model}"}

    # 2. Optional Online Fallback ONLY when --mode hybrid is explicitly requested
    if mode_clean == "hybrid":
        groq_key = get_env_value("GROQ_API_KEY", "").strip()
        if groq_key:
            cloud_text = _try_call_llm(
                "https://api.groq.com/openai/v1/chat/completions",
                {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"},
                "llama-3.3-70b-versatile",
                45.0,
            )
            if cloud_text:
                ok, issues = verify_ai_insight_against_kpi(cloud_text, kpi)
                if ok:
                    return cloud_text, "groq/llama-3.3-70b-versatile", {"passed": True, "issues": [], "fallback_used": False}
                verification_log = {
                    "passed": False,
                    "issues": issues,
                    "fallback_used": True,
                    "rejected_provider": "groq/llama-3.3-70b-versatile",
                }

    # 3. Verified deterministic SQL-grounded fallback (100% accurate numbers, zero hallucination)
    verification_log["fallback_used"] = True
    return _build_deterministic_insight(facts), "deterministic-offline-verified", verification_log


def _append_insight_to_markdown(md_path: Path, insight_text: str, provider_used: str) -> None:
    if not md_path.exists():
        return
    current = md_path.read_text(encoding="utf-8")
    addition = (
        f"\n## 7. Nhận xét tự động (AI Insight — `{provider_used}`)\n\n"
        f"{insight_text.strip()}\n"
    )
    md_path.write_text(current + addition, encoding="utf-8")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.analytics_cli",
        description="Team-Agents & OpenClaw Offline Analytics CLI (ETL, SQL KPI, Read-Only SQL, Auto-Report).",
    )
    parser.add_argument("--workspace", default="", help="Đường dẫn thư mục workspace (mặc định dùng workspace hiện tại).")
    parser.add_argument("--warehouse", default=DEFAULT_WAREHOUSE_REL, help="Đường dẫn tương đối tới SQLite warehouse.")
    parser.add_argument("--raw-dir", default=DEFAULT_RAW_DIR, help="Thư mục chứa dữ liệu nguồn thô.")

    sub = parser.add_subparsers(dest="command", required=True)

    p_etl = sub.add_parser("etl", help="Chạy ETL làm sạch dữ liệu đa nguồn (JSON/Excel/CSV) nạp vào SQLite.")
    p_etl.add_argument("--auto-seed", action="store_true", help="Tự tạo bộ dữ liệu mẫu đa nguồn nếu chưa có.")

    p_kpi = sub.add_parser("kpi", help="Truy vấn KPI bằng SQL JOIN + CTE + Window Functions.")
    p_kpi.add_argument("--period", choices=("daily", "weekly", "monthly"), default="monthly")

    p_sql = sub.add_parser("sql", help="Thực thi truy vấn SQL chỉ đọc (SELECT/WITH) trên sales_warehouse.db.")
    p_sql.add_argument("--query", required=True, help="Câu lệnh SQL SELECT/WITH.")
    p_sql.add_argument("--max-rows", type=int, default=100)

    p_rep = sub.add_parser("report", help="Xuất báo cáo định kỳ (.md/.docx/.png) kèm AI Insight Offline/Hybrid.")
    p_rep.add_argument("--period", choices=("daily", "weekly", "monthly"), default="monthly")
    p_rep.add_argument("--formats", default="md,docx", help="Danh sách định dạng cách nhau bằng dấu phẩy: md,docx")
    p_rep.add_argument("--mode", choices=("offline", "hybrid"), default="offline")
    p_rep.add_argument("--model", default="qwen2.5:3b", help="Model Ollama local cho AI Insight.")
    p_rep.add_argument("--no-ai-insight", action="store_true", help="Bỏ qua bước gọi LLM tạo nhận xét.")
    p_rep.add_argument("--no-chart", action="store_true", help="Bỏ qua bước vẽ biểu đồ PNG.")
    p_rep.add_argument("--no-etl", action="store_true", help="Không chạy lại ETL trước khi xuất báo cáo.")

    args = parser.parse_args(argv)
    ws = Path(args.workspace).resolve() if args.workspace else get_workspace_dir()

    try:
        if args.command == "etl":
            out = run_etl_pipeline(
                workspace_override=ws,
                raw_dir=args.raw_dir,
                warehouse_rel=args.warehouse,
                auto_seed=args.auto_seed,
            )
        elif args.command == "kpi":
            out = compute_kpi_report(
                workspace_override=ws,
                period=args.period,
                warehouse_rel=args.warehouse,
            )
        elif args.command == "sql":
            out = execute_readonly_warehouse_sql(
                args.query,
                workspace_override=ws,
                warehouse_rel=args.warehouse,
                max_rows=args.max_rows,
            )
        elif args.command == "report":
            fmts = [f.strip().lower() for f in args.formats.split(",") if f.strip()]
            out = generate_periodic_report(
                workspace_override=ws,
                period=args.period,
                formats=fmts or ["md", "docx"],
                warehouse_rel=args.warehouse,
                raw_dir=args.raw_dir,
                auto_etl=not args.no_etl,
                auto_seed=True,
                include_chart=not args.no_chart,
            )
            if not args.no_ai_insight:
                kpi = compute_kpi_report(workspace_override=ws, period=args.period, warehouse_rel=args.warehouse)
                insight, provider_used, verification = generate_ai_executive_insight(
                    kpi, mode=args.mode, ollama_model=args.model
                )
                for art in out.get("artifacts") or []:
                    if art["path"].endswith(".md"):
                        md_file = ws / art["path"]
                        _append_insight_to_markdown(md_file, insight, provider_used)
                        if md_file.exists():
                            art["size_bytes"] = md_file.stat().st_size
                out["ai_insight"] = {
                    "provider": provider_used,
                    "verification": verification,
                    "text": insight,
                }
        else:
            raise ValueError(f"Lệnh không hỗ trợ: {args.command}")

        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
