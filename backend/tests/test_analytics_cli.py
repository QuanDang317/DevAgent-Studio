import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend import analytics_cli, data_pipeline


class AnalyticsCliAndOpenClawBridgeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = TemporaryDirectory()
        self._ws = Path(self._tmpdir.name) / "ws_cli"
        self._ws.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_readonly_sql_allows_select_and_blocks_mutations(self) -> None:
        data_pipeline.run_etl_pipeline(workspace_override=self._ws, auto_seed=True)

        ok_res = analytics_cli.execute_readonly_warehouse_sql(
            "SELECT region, COUNT(*) AS cnt FROM customers GROUP BY region ORDER BY cnt DESC",
            workspace_override=self._ws,
        )
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["row_count"], 3)

        for bad_sql in (
            "DROP TABLE orders",
            "DELETE FROM customers",
            "UPDATE products SET unit_price = 1",
            "SELECT 1; DROP TABLE orders",
            "PRAGMA table_info(orders)",
        ):
            with self.assertRaises(ValueError):
                analytics_cli.execute_readonly_warehouse_sql(bad_sql, workspace_override=self._ws)

    def test_cli_etl_kpi_and_offline_report_with_deterministic_fallback(self) -> None:
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            rc1 = analytics_cli.main(["--workspace", str(self._ws), "etl", "--auto-seed"])
        self.assertEqual(rc1, 0)
        etl_out = json.loads(buf1.getvalue())
        self.assertTrue(etl_out["ok"])
        self.assertEqual(etl_out["loaded"]["customers"], 8)

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = analytics_cli.main(["--workspace", str(self._ws), "kpi", "--period", "monthly"])
        self.assertEqual(rc2, 0)
        kpi_out = json.loads(buf2.getvalue())
        self.assertTrue(kpi_out["ok"])
        self.assertGreater(kpi_out["headline"]["total_net_revenue"], 0)

        # Simulate Ollama unreachable in --mode offline -> must NEVER call Groq and must still produce deterministic insight
        buf3 = io.StringIO()
        with patch("backend.analytics_cli.httpx.Client.post", side_effect=OSError("ollama offline")), \
             redirect_stdout(buf3):
            rc3 = analytics_cli.main(
                ["--workspace", str(self._ws), "report", "--period", "monthly", "--mode", "offline", "--formats", "md,docx"]
            )
        self.assertEqual(rc3, 0)
        rep_out = json.loads(buf3.getvalue())
        self.assertTrue(rep_out["ok"])
        self.assertEqual(rep_out["ai_insight"]["provider"], "deterministic-offline-verified")
        md_rel = next(a["path"] for a in rep_out["artifacts"] if a["path"].endswith(".md"))
        md_text = (self._ws / md_rel).read_text(encoding="utf-8")
        self.assertIn("Nhận xét tự động", md_text)

    def test_fact_verification_guardrail_catches_sign_inversion_and_hallucinated_share(self) -> None:
        fake_kpi = {
            "period": "monthly",
            "headline": {
                "total_net_revenue": 390767.5,
                "total_gross_profit": 194167.5,
                "gross_margin_pct": 49.69,
                "overall_aov": 3793.86,
                "cancel_rate_pct": 8.33,
                "latest_period": {
                    "period_key": "2026-11",
                    "net_revenue": 175176.5,
                    "prev_revenue": 213431.0,
                    "growth_pct": -17.92,
                },
            },
            "regions": [{"region": "Miền Bắc", "net_revenue": 179117.5, "revenue_share_pct": 45.84}],
            "top_products_by_category": [{"product_name": "AI Edge Server Node", "net_revenue": 117840.0}],
            "latest_etl": {"rejected_rows": 8},
        }
        hallucinated = (
            "1. Doanh thu của tháng này tăng 17.92%, đạt $390,767.50 USD.\n"
            "2. Khu vực Miền Bắc dẫn đầu với doanh thu $179,117.50, chiếm tỷ trọng 24.43%."
        )
        ok, issues = analytics_cli.verify_ai_insight_against_kpi(hallucinated, fake_kpi)
        self.assertFalse(ok)
        self.assertEqual(len(issues), 3)

        accurate = (
            "- Tổng doanh thu đạt $390,767.50; kỳ gần nhất (2026-11) đạt $175,176.50, giảm 17.92% so với kỳ trước.\n"
            "- Khu vực Miền Bắc dẫn đầu với doanh thu $179,117.50, tỷ trọng 45.84% tổng doanh thu."
        )
        ok2, issues2 = analytics_cli.verify_ai_insight_against_kpi(accurate, fake_kpi)
        self.assertTrue(ok2)
        self.assertEqual(issues2, [])


if __name__ == "__main__":
    unittest.main()
