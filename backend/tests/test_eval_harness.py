import tempfile
import unittest
from pathlib import Path

from backend.eval_harness import (
    DEFAULT_CASES_PATH,
    format_markdown_report,
    grade_case_evidence,
    load_eval_cases,
    main,
    run_benchmark,
)


class EvalHarnessTests(unittest.TestCase):
    def test_example_cases_schema_and_count(self):
        cases = load_eval_cases(DEFAULT_CASES_PATH)
        self.assertGreaterEqual(len(cases), 6)
        ids = {c["id"] for c in cases}
        for expected_id in (
            "bugfix_api_regression",
            "git_env_order_dependency",
            "feature_with_review",
            "rag_doc_research",
            "data_duckdb_analysis",
            "security_hardening_check",
        ):
            self.assertIn(expected_id, ids)

        for c in cases:
            self.assertTrue(c["category"])
            self.assertTrue(c["prompt"])
            self.assertIn("verification", c)

    def test_run_benchmark_simulated_compares_modes_and_metrics(self):
        summary = run_benchmark(DEFAULT_CASES_PATH, mode="simulated")
        self.assertEqual(summary["mode"], "simulated")
        self.assertGreaterEqual(summary["total_cases"], 6)

        for exec_mode in ("single_agent", "multi_agent"):
            stats = summary["modes"][exec_mode]
            self.assertIn("pass_rate", stats)
            self.assertIn("human_interventions", stats)
            self.assertIn("avg_intervention_minutes", stats)
            self.assertIn("avg_cost_usd_per_pass", stats)
            self.assertIn("total_cost_usd", stats)
            self.assertIn("total_tokens", stats)
            self.assertIn("avg_elapsed_s", stats)
            self.assertGreaterEqual(stats["pass_rate"], 0.0)
            self.assertLessEqual(stats["pass_rate"], 1.0)

        single_stats = summary["modes"]["single_agent"]
        multi_stats = summary["modes"]["multi_agent"]
        self.assertGreater(multi_stats["pass_rate"], single_stats["pass_rate"])
        self.assertLess(multi_stats["avg_intervention_minutes"], single_stats["avg_intervention_minutes"])

        recs = summary["category_recommendations"]
        self.assertIn("bugfix", recs)
        self.assertIn("research", recs)
        self.assertEqual(recs["bugfix"]["recommended"], "multi_agent")
        self.assertEqual(recs["research"]["recommended"], "single_agent")

        md = format_markdown_report(summary)
        self.assertIn("Overall Comparison", md)
        self.assertIn("Per-Category Recommendation", md)
        self.assertIn("single_agent", md)
        self.assertIn("multi_agent", md)
        self.assertIn("Avg Intervention (min)", md)
        self.assertIn("Avg Cost / Pass (USD)", md)

    def test_grade_case_evidence_catches_unverified_and_missing_citations(self):
        case_cit = {
            "id": "cit_test",
            "category": "research",
            "prompt": "Cite source",
            "verification": {"requires_citations": True},
        }
        fail_cit = grade_case_evidence(case_cit, {"verified": True, "sources_cited": []})
        self.assertFalse(fail_cit["passed"])
        self.assertTrue(any("citation" in r.lower() for r in fail_cit["reasons"]))

        ok_cit = grade_case_evidence(case_cit, {"verified": True, "sources_cited": ["README.md"]})
        self.assertTrue(ok_cit["passed"])

    def test_cli_writes_markdown_report(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            out_md = Path(tmp_dir) / "report.md"
            rc = main(["--cases", str(DEFAULT_CASES_PATH), "--mode", "simulated", "--out", str(out_md)])
            self.assertEqual(rc, 0)
            self.assertTrue(out_md.is_file())
            content = out_md.read_text(encoding="utf-8")
            self.assertIn("Team-Agents Evaluation Benchmark Report", content)


if __name__ == "__main__":
    unittest.main()
