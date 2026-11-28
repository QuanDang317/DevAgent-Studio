import asyncio
import calendar
import json
import uuid
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Coroutine, Dict, List, Optional

from backend import database as db
from backend.config import get_workspace_dir
from backend.data_pipeline import (
    DEFAULT_RAW_DIR,
    DEFAULT_WAREHOUSE_REL,
    VALID_REPORT_PERIODS,
    generate_periodic_report,
)
from backend.tools import _resolve_safe_path


def ensure_scheduler_schema() -> None:
    """Create additive SQLite table for periodic auto-report schedules."""
    with db.get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS report_schedules (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                period TEXT NOT NULL CHECK(period IN ('daily', 'weekly', 'monthly')),
                run_hour INTEGER NOT NULL DEFAULT 8 CHECK(run_hour >= 0 AND run_hour <= 23),
                run_minute INTEGER NOT NULL DEFAULT 0 CHECK(run_minute >= 0 AND run_minute <= 59),
                day_of_week INTEGER NOT NULL DEFAULT 0 CHECK(day_of_week >= 0 AND day_of_week <= 6),
                day_of_month INTEGER NOT NULL DEFAULT 1 CHECK(day_of_month >= 1 AND day_of_month <= 28),
                formats_json TEXT NOT NULL DEFAULT '["md", "docx"]',
                warehouse_rel TEXT NOT NULL DEFAULT 'analytics/sales_warehouse.db',
                raw_dir TEXT NOT NULL DEFAULT 'raw_data',
                auto_etl INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                workspace_path TEXT NOT NULL DEFAULT '',
                last_run_at TEXT NOT NULL DEFAULT '',
                next_run_at TEXT NOT NULL DEFAULT '',
                last_status TEXT NOT NULL DEFAULT 'idle',
                last_error TEXT NOT NULL DEFAULT '',
                last_report_paths_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_report_schedules_due
                ON report_schedules(enabled, next_run_at);
            """
        )


def compute_next_run_at(
    period: str,
    run_hour: int = 8,
    run_minute: int = 0,
    day_of_week: int = 0,
    day_of_month: int = 1,
    after_dt: Optional[datetime] = None,
) -> str:
    """Compute next scheduled execution timestamp (ISO-8601 local timezone) strictly after after_dt."""
    p = (period or "daily").strip().lower()
    if p not in VALID_REPORT_PERIODS:
        raise ValueError(f"Chu kỳ không hợp lệ: {period}")
    ref = (after_dt or datetime.now().astimezone()).replace(second=0, microsecond=0)
    candidate = ref.replace(hour=run_hour, minute=run_minute)

    if p == "daily":
        if candidate <= ref:
            candidate += timedelta(days=1)
        return candidate.isoformat()

    if p == "weekly":
        days_ahead = (day_of_week - ref.weekday()) % 7
        candidate = (ref + timedelta(days=days_ahead)).replace(hour=run_hour, minute=run_minute)
        if candidate <= ref:
            candidate += timedelta(days=7)
        return candidate.isoformat()

    # monthly (day_of_month clamped 1..28 so every month is valid)
    dom = max(1, min(28, int(day_of_month)))
    candidate = ref.replace(day=dom, hour=run_hour, minute=run_minute)
    if candidate <= ref:
        year = ref.year + (1 if ref.month == 12 else 0)
        month = 1 if ref.month == 12 else ref.month + 1
        max_day = calendar.monthrange(year, month)[1]
        candidate = ref.replace(year=year, month=month, day=min(dom, max_day), hour=run_hour, minute=run_minute)
    return candidate.isoformat()


def _row_to_schedule(row: Any) -> Dict[str, Any]:
    d = dict(row)
    d["auto_etl"] = bool(d.get("auto_etl", 1))
    d["enabled"] = bool(d.get("enabled", 1))
    try:
        d["formats"] = json.loads(d.pop("formats_json", '["md", "docx"]') or '["md", "docx"]')
    except Exception:
        d["formats"] = ["md", "docx"]
    try:
        d["last_report_paths"] = json.loads(d.pop("last_report_paths_json", "[]") or "[]")
    except Exception:
        d["last_report_paths"] = []
    return d


def list_schedules() -> List[Dict[str, Any]]:
    ensure_scheduler_schema()
    with db.get_conn() as conn:
        rows = conn.execute("SELECT * FROM report_schedules ORDER BY created_at DESC").fetchall()
    return [_row_to_schedule(r) for r in rows]


def get_schedule(schedule_id: str) -> Optional[Dict[str, Any]]:
    ensure_scheduler_schema()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM report_schedules WHERE id = ?", (schedule_id,)).fetchone()
    return _row_to_schedule(row) if row else None


def create_schedule(
    name: str,
    period: str = "daily",
    run_hour: int = 8,
    run_minute: int = 0,
    day_of_week: int = 0,
    day_of_month: int = 1,
    formats: Optional[List[str]] = None,
    warehouse_rel: str = DEFAULT_WAREHOUSE_REL,
    raw_dir: str = DEFAULT_RAW_DIR,
    auto_etl: bool = True,
    enabled: bool = True,
    workspace_path: Optional[str] = None,
) -> Dict[str, Any]:
    ensure_scheduler_schema()
    p = (period or "daily").strip().lower()
    if p not in VALID_REPORT_PERIODS:
        raise ValueError(f"Chu kỳ không hợp lệ: {period}")
    clean_formats = [f.strip().lower().lstrip(".") for f in (formats or ["md", "docx"]) if f.strip()]
    if not clean_formats:
        clean_formats = ["md", "docx"]
    ws_str = (workspace_path or "").strip() or str(get_workspace_dir())
    ws_path = Path(ws_str).resolve()
    wh_clean = warehouse_rel.strip() or DEFAULT_WAREHOUSE_REL
    raw_clean = raw_dir.strip() or DEFAULT_RAW_DIR
    # Fail fast on path traversal when creating schedule
    _resolve_safe_path(wh_clean, workspace_override=ws_path)
    _resolve_safe_path(raw_clean, workspace_override=ws_path)
    sid = f"sched-{uuid.uuid4().hex[:10]}"
    now = db.utc_now()
    next_run = compute_next_run_at(p, run_hour, run_minute, day_of_week, day_of_month)

    with db.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO report_schedules (
                id, name, period, run_hour, run_minute, day_of_week, day_of_month,
                formats_json, warehouse_rel, raw_dir, auto_etl, enabled,
                workspace_path, next_run_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                name.strip(),
                p,
                int(run_hour),
                int(run_minute),
                int(day_of_week),
                int(day_of_month),
                json.dumps(clean_formats, ensure_ascii=False),
                warehouse_rel.strip() or DEFAULT_WAREHOUSE_REL,
                raw_dir.strip() or DEFAULT_RAW_DIR,
                1 if auto_etl else 0,
                1 if enabled else 0,
                ws_str,
                next_run,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM report_schedules WHERE id = ?", (sid,)).fetchone()
    return _row_to_schedule(row)


def update_schedule(schedule_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    existing = get_schedule(schedule_id)
    if not existing:
        return None
    fields: Dict[str, Any] = {}
    if updates.get("name") is not None:
        fields["name"] = str(updates["name"]).strip()
    if updates.get("period") is not None:
        p = str(updates["period"]).strip().lower()
        if p not in VALID_REPORT_PERIODS:
            raise ValueError(f"Chu kỳ không hợp lệ: {p}")
        fields["period"] = p
    for int_key in ("run_hour", "run_minute", "day_of_week", "day_of_month"):
        if updates.get(int_key) is not None:
            fields[int_key] = int(updates[int_key])
    if updates.get("formats") is not None:
        fmts = [str(f).strip().lower().lstrip(".") for f in updates["formats"] if str(f).strip()]
        fields["formats_json"] = json.dumps(fmts or ["md", "docx"], ensure_ascii=False)
    if updates.get("auto_etl") is not None:
        fields["auto_etl"] = 1 if updates["auto_etl"] else 0
    if updates.get("enabled") is not None:
        fields["enabled"] = 1 if updates["enabled"] else 0

    if not fields:
        return existing

    # Recompute next_run_at if timing changed
    period_eff = fields.get("period", existing["period"])
    hour_eff = fields.get("run_hour", existing["run_hour"])
    min_eff = fields.get("run_minute", existing["run_minute"])
    dow_eff = fields.get("day_of_week", existing["day_of_week"])
    dom_eff = fields.get("day_of_month", existing["day_of_month"])
    fields["next_run_at"] = compute_next_run_at(period_eff, hour_eff, min_eff, dow_eff, dom_eff)
    fields["updated_at"] = db.utc_now()

    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [schedule_id]
    with db.get_conn() as conn:
        conn.execute(f"UPDATE report_schedules SET {set_clause} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM report_schedules WHERE id = ?", (schedule_id,)).fetchone()
    return _row_to_schedule(row) if row else None


def delete_schedule(schedule_id: str) -> bool:
    ensure_scheduler_schema()
    with db.get_conn() as conn:
        cur = conn.execute("DELETE FROM report_schedules WHERE id = ?", (schedule_id,))
        return cur.rowcount > 0


class ReportScheduler:
    """Lightweight asyncio periodic report scheduler (daily/weekly/monthly) with no external cron dependencies."""

    def __init__(self, poll_interval_seconds: float = 30.0) -> None:
        self._poll_interval = max(1.0, float(poll_interval_seconds))
        self._running = False
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._broadcast_cb: Optional[Callable[[str, Any], Coroutine[Any, Any, None]]] = None

    def set_broadcaster(self, cb: Callable[[str, Any], Coroutine[Any, Any, None]]) -> None:
        self._broadcast_cb = cb

    async def _emit(self, event: str, data: Any) -> None:
        if self._broadcast_cb:
            with suppress(Exception):
                await self._broadcast_cb(event, data)

    async def start(self) -> None:
        if self._running:
            return
        ensure_scheduler_schema()
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="report-scheduler-loop")

    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.run_due_schedules()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(self._poll_interval)

    async def execute_schedule(
        self,
        schedule_id: str,
        now_dt: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Run one schedule immediately (ETL -> SQL KPI -> .md/.docx/.png) and update run metadata."""
        async with self._lock:
            sched = get_schedule(schedule_id)
            if not sched:
                raise ValueError(f"Không tìm thấy lịch báo cáo: {schedule_id}")
            ws = Path(sched["workspace_path"]) if sched.get("workspace_path") else get_workspace_dir()
            run_dt = now_dt or datetime.now().astimezone()
            next_run = compute_next_run_at(
                sched["period"],
                sched["run_hour"],
                sched["run_minute"],
                sched["day_of_week"],
                sched["day_of_month"],
                after_dt=run_dt,
            )
            try:
                report_res = await asyncio.to_thread(
                    generate_periodic_report,
                    workspace_override=ws,
                    period=sched["period"],
                    formats=sched["formats"],
                    warehouse_rel=sched["warehouse_rel"],
                    raw_dir=sched["raw_dir"],
                    auto_etl=sched["auto_etl"],
                    auto_seed=True,
                )
                paths = [a["path"] for a in report_res.get("artifacts") or []]
                with db.get_conn() as conn:
                    conn.execute(
                        """
                        UPDATE report_schedules
                        SET last_run_at = ?, next_run_at = ?, last_status = 'ok',
                            last_error = '', last_report_paths_json = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            run_dt.isoformat(),
                            next_run,
                            json.dumps(paths, ensure_ascii=False),
                            db.utc_now(),
                            schedule_id,
                        ),
                    )
                updated = get_schedule(schedule_id)
                await self._emit("schedule_updated", updated)
                await self._emit("files_updated", {"schedule_id": schedule_id, "reports": paths})
                return {"ok": True, "schedule": updated, "report": report_res}
            except Exception as exc:
                err_txt = str(exc)[:500]
                with db.get_conn() as conn:
                    conn.execute(
                        """
                        UPDATE report_schedules
                        SET last_run_at = ?, next_run_at = ?, last_status = 'error',
                            last_error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (run_dt.isoformat(), next_run, err_txt, db.utc_now(), schedule_id),
                    )
                updated = get_schedule(schedule_id)
                await self._emit("schedule_updated", updated)
                return {"ok": False, "schedule": updated, "error": err_txt}

    async def run_due_schedules(self, now_dt: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Find all enabled schedules whose next_run_at <= now_dt and execute them sequentially."""
        ensure_scheduler_schema()
        ref = now_dt or datetime.now().astimezone()
        ref_iso = ref.isoformat()
        with db.get_conn() as conn:
            rows = conn.execute(
                """
                SELECT id, next_run_at FROM report_schedules
                WHERE enabled = 1 AND next_run_at != ''
                ORDER BY next_run_at ASC
                """
            ).fetchall()

        due_ids: List[str] = []
        for r in rows:
            try:
                nxt = datetime.fromisoformat(r["next_run_at"])
                if nxt <= ref:
                    due_ids.append(r["id"])
            except (ValueError, TypeError):
                if r["next_run_at"] <= ref_iso:
                    due_ids.append(r["id"])

        results: List[Dict[str, Any]] = []
        for sid in due_ids:
            results.append(await self.execute_schedule(sid, now_dt=ref))
        return results


report_scheduler = ReportScheduler()
