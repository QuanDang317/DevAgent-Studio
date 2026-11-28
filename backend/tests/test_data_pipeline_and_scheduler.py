import asyncio
import sqlite3
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient

from backend import config, database as db, data_pipeline, report_scheduler
from backend.main import app
from backend.security import SESSION_TOKEN


class DataPipelineAndSchedulerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = TemporaryDirectory()
        self._ws = Path(self._tmpdir.name) / "ws_analytics"
        self._ws.mkdir(parents=True, exist_ok=True)
        self._orig_db_path = db.DB_PATH
        self._orig_cfg_db_path = config.DB_PATH
        test_db = Path(self._tmpdir.name) / "test_scheduler.db"
        db.DB_PATH = test_db
        config.DB_PATH = test_db
        db.init_db()
        report_scheduler.ensure_scheduler_schema()

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db_path
        config.DB_PATH = self._orig_cfg_db_path
        self._tmpdir.cleanup()

    def test_etl_multi_source_cleaning_quarantine_and_idempotency(self) -> None:
        r1 = data_pipeline.run_etl_pipeline(workspace_override=self._ws, auto_seed=True)
        self.assertTrue(r1["ok"])
        self.assertTrue(r1["seeded_sample_data"])
        self.assertEqual(r1["loaded"]["customers"], 8)
        self.assertEqual(r1["loaded"]["products"], 6)
        self.assertGreaterEqual(r1["loaded"]["orders"], 100)
        self.assertGreater(r1["loaded"]["order_items"], r1["loaded"]["orders"])
        # Must quarantine dirty rows: empty cust, dup cust, dup prod, neg price prod, dup order line, bad date, neg qty, orphan FK
        self.assertGreaterEqual(r1["rejected_rows"], 7)

        # Verify normalized Vietnamese regions & FK enforcement inside relational SQLite DB
        wh_path = self._ws / r1["warehouse_path"]
        conn = sqlite3.connect(str(wh_path))
        try:
            regions = {row[0] for row in conn.execute("SELECT DISTINCT region FROM customers").fetchall()}
            self.assertEqual(regions, {"Miền Bắc", "Miền Trung", "Miền Nam"})
            c1 = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
            o1 = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            i1 = conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0]
            rej_count = conn.execute("SELECT COUNT(*) FROM etl_rejects WHERE run_id = ?", (r1["run_id"],)).fetchone()[0]
            self.assertEqual(rej_count, r1["rejected_rows"])
        finally:
            conn.close()

        # Run ETL a second time -> idempotent upsert MUST keep exact same clean row counts
        r2 = data_pipeline.run_etl_pipeline(workspace_override=self._ws, auto_seed=False)
        self.assertTrue(r2["ok"])
        conn = sqlite3.connect(str(wh_path))
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0], c1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0], o1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM order_items").fetchone()[0], i1)
        finally:
            conn.close()

        # Inject NaN and Inf rows into orders_raw.csv -> MUST be quarantined cleanly (no SQLite IntegrityError)
        ord_csv = self._ws / "raw_data" / "orders_raw.csv"
        with ord_csv.open("a", encoding="utf-8", newline="") as fh:
            fh.write("ORD-NAN-1,1,2026-11-28,CUST-001,PROD-01,1,NaN,0.0,completed,Direct\n")
            fh.write("ORD-INF-1,1,2026-11-28,CUST-001,PROD-01,1,inf,0.0,completed,Direct\n")
        r3 = data_pipeline.run_etl_pipeline(workspace_override=self._ws, auto_seed=False)
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["rejected_rows"], r1["rejected_rows"] + 2)

    def test_kpi_sql_join_cte_window_functions_for_daily_weekly_monthly(self) -> None:
        data_pipeline.run_etl_pipeline(workspace_override=self._ws, auto_seed=True)

        for period in ("daily", "weekly", "monthly"):
            kpi = data_pipeline.compute_kpi_report(workspace_override=self._ws, period=period)
            self.assertTrue(kpi["ok"])
            self.assertEqual(kpi["period"], period)
            self.assertGreater(kpi["headline"]["total_net_revenue"], 0)
            self.assertGreater(kpi["headline"]["total_gross_profit"], 0)
            self.assertGreaterEqual(len(kpi["trend"]), 2)
            # First period has prev_revenue=None; second period must have computed LAG & growth_pct
            self.assertIsNone(kpi["trend"][0]["prev_revenue"])
            self.assertIsNotNone(kpi["trend"][1]["prev_revenue"])
            self.assertIsNotNone(kpi["trend"][1]["rolling_7p_revenue"])
            # Regional revenue share sums to ~100%
            total_share = sum(float(r["revenue_share_pct"]) for r in kpi["regions"])
            self.assertAlmostEqual(total_share, 100.0, delta=0.2)
            # Top products ranked per category
            self.assertTrue(all(1 <= p["category_rank"] <= 3 for p in kpi["top_products_by_category"]))
            # Top customers ranked via DENSE_RANK
            self.assertGreaterEqual(len(kpi["top_customers"]), 1)
            self.assertEqual(kpi["top_customers"][0]["ltv_rank"], 1)

    def test_periodic_report_generates_md_docx_and_png_offline(self) -> None:
        res = data_pipeline.generate_periodic_report(
            workspace_override=self._ws,
            period="weekly",
            formats=("md", "docx"),
            auto_etl=True,
            auto_seed=True,
            include_chart=True,
        )
        self.assertTrue(res["ok"])
        paths = [a["path"] for a in res["artifacts"]]
        self.assertTrue(any(p.endswith(".png") for p in paths))
        self.assertTrue(any(p.endswith(".md") for p in paths))
        self.assertTrue(any(p.endswith(".docx") for p in paths))

        md_rel = next(p for p in paths if p.endswith(".md"))
        docx_rel = next(p for p in paths if p.endswith(".docx"))
        md_text = (self._ws / md_rel).read_text(encoding="utf-8")
        self.assertIn("Báo Cáo KPI Kinh Doanh Tự Động", md_text)
        self.assertIn("etl_rejects", md_text)

        doc = Document(str(self._ws / docx_rel))
        full_doc_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Báo Cáo KPI Kinh Doanh Tự Động", full_doc_text)
        self.assertGreaterEqual(len(doc.tables), 3)

    def test_scheduler_next_run_calculation_and_due_execution(self) -> None:
        base = datetime(2026, 11, 28, 10, 0).astimezone()
        nxt_daily = datetime.fromisoformat(report_scheduler.compute_next_run_at("daily", 8, 30, after_dt=base))
        self.assertEqual((nxt_daily.day, nxt_daily.hour, nxt_daily.minute), (29, 8, 30))

        nxt_weekly = datetime.fromisoformat(
            report_scheduler.compute_next_run_at("weekly", 9, 0, day_of_week=0, after_dt=base)
        )
        self.assertEqual(nxt_weekly.weekday(), 0)
        self.assertGreater(nxt_weekly, base)

        nxt_monthly = datetime.fromisoformat(
            report_scheduler.compute_next_run_at("monthly", 7, 15, day_of_month=1, after_dt=base)
        )
        self.assertEqual((nxt_monthly.month, nxt_monthly.day, nxt_monthly.hour, nxt_monthly.minute), (12, 1, 7, 15))

        sched = report_scheduler.create_schedule(
            name="Báo cáo ngày tự động",
            period="daily",
            run_hour=8,
            run_minute=0,
            formats=["md", "docx"],
            workspace_path=str(self._ws),
        )
        # Force next_run_at into the past so run_due_schedules picks it up
        past_iso = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat()
        with db.get_conn() as conn:
            conn.execute("UPDATE report_schedules SET next_run_at = ? WHERE id = ?", (past_iso, sched["id"]))

        scheduler = report_scheduler.ReportScheduler(poll_interval_seconds=60.0)
        results = asyncio.run(scheduler.run_due_schedules())
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"])
        updated = results[0]["schedule"]
        self.assertEqual(updated["last_status"], "ok")
        self.assertGreaterEqual(len(updated["last_report_paths"]), 2)
        self.assertGreater(datetime.fromisoformat(updated["next_run_at"]), datetime.now().astimezone())

    def test_analytics_and_schedule_http_endpoints(self) -> None:
        headers = {"X-Session-Token": SESSION_TOKEN, "Origin": "http://localhost:8899"}
        with patch("backend.main.get_workspace_dir", return_value=self._ws):
            with TestClient(app) as client:
                r_etl = client.post("/api/analytics/etl", json={"auto_seed": True}, headers=headers)
                self.assertEqual(r_etl.status_code, 200)
                self.assertTrue(r_etl.json()["ok"])

                r_kpi = client.get("/api/analytics/kpi?period=monthly", headers=headers)
                self.assertEqual(r_kpi.status_code, 200)
                self.assertGreater(r_kpi.json()["headline"]["total_net_revenue"], 0)

                r_sched = client.post(
                    "/api/schedules",
                    json={"name": "Báo cáo tuần", "period": "weekly", "run_hour": 8, "run_minute": 30},
                    headers=headers,
                )
                self.assertEqual(r_sched.status_code, 200)
                sid = r_sched.json()["schedule"]["id"]

                r_now = client.post(f"/api/schedules/{sid}/run-now", headers=headers)
                self.assertEqual(r_now.status_code, 200)
                self.assertTrue(r_now.json()["ok"])
                self.assertGreaterEqual(len(r_now.json()["report"]["artifacts"]), 2)

                r_del = client.delete(f"/api/schedules/{sid}", headers=headers)
                self.assertEqual(r_del.status_code, 200)


if __name__ == "__main__":
    unittest.main()
