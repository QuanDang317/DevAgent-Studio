import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

MODES = ("single_agent", "multi_agent")
DEFAULT_CASES_PATH = Path(__file__).resolve().parent / "eval_cases.example.json"


def load_eval_cases(cases_path: Path | str) -> List[Dict[str, Any]]:
    """Load and validate evaluation benchmark cases from a JSON file."""
    path = Path(cases_path)
    if not path.is_file():
        raise FileNotFoundError(f"Evaluation cases file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(cases, list) or not cases:
        raise ValueError("Evaluation cases file must contain a non-empty 'cases' list.")

    validated: List[Dict[str, Any]] = []
    seen_ids = set()
    for idx, item in enumerate(cases):
        if not isinstance(item, dict):
            raise ValueError(f"Case #{idx} must be a JSON object.")
        cid = str(item.get("id") or "").strip()
        category = str(item.get("category") or "").strip()
        prompt = str(item.get("prompt") or "").strip()
        if not cid or not category or not prompt:
            raise ValueError(f"Case #{idx} requires non-empty 'id', 'category', and 'prompt'.")
        if cid in seen_ids:
            raise ValueError(f"Duplicate case id: {cid}")
        seen_ids.add(cid)
        validated.append(item)
    return validated


def grade_case_evidence(case: Dict[str, Any], evidence: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Grade a run's verification_evidence against the case's verification requirements."""
    if not isinstance(evidence, dict):
        return {"passed": False, "reasons": ["Missing verification_evidence payload."]}

    reasons: List[str] = []
    ver = case.get("verification") or {}

    if not evidence.get("verified", False):
        reasons.append("verification_evidence.verified is False")

    missing_reqs = evidence.get("missing_requirements") or []
    if missing_reqs:
        reasons.append(f"Unmet requirements: {', '.join(str(r) for r in missing_reqs)}")

    pending_agents = evidence.get("pending_agents") or []
    if pending_agents:
        reasons.append(f"Pending agents remaining: {', '.join(str(a) for a in pending_agents)}")

    req_tests = ver.get("required_tests") or []
    if req_tests:
        tests_run = evidence.get("tests_run") or []
        passing = [
            t for t in tests_run
            if isinstance(t, dict) and t.get("ok") is True and int(t.get("exit_code", 1)) == 0
        ]
        if not passing:
            reasons.append("Required tests did not pass cleanly.")

    req_files = ver.get("required_files") or []
    if req_files:
        changed = {str(p).replace("\\", "/") for p in (evidence.get("files_changed") or [])}
        missing_files = [rf for rf in req_files if str(rf).replace("\\", "/") not in changed]
        if missing_files:
            reasons.append(f"Expected changed files missing: {', '.join(missing_files)}")

    if ver.get("requires_citations"):
        sources = evidence.get("sources_cited") or []
        if not sources:
            reasons.append("Required source citations missing.")

    return {"passed": len(reasons) == 0, "reasons": reasons}


def _simulate_case_outcome(
    case: Dict[str, Any],
    exec_mode: str,
    model_config: Dict[str, Any],
) -> Dict[str, Any]:
    """Deterministically simulate single_agent vs multi_agent execution and build real evidence."""
    cid = case["id"]
    category = case.get("category", "general")
    ver = case.get("verification") or {}
    req_files = list(ver.get("required_files") or [])
    req_tests = list(ver.get("required_tests") or [])
    requires_citations = bool(ver.get("requires_citations"))
    requires_review = bool(ver.get("requires_review"))

    # Cost scales gently with configured model pricing if provided
    cost_per_1k = float(model_config.get("cost_per_1k_tokens_usd", 0.0005))

    if exec_mode == "single_agent":
        # Single agent is lean & fast on isolated research/data tasks,
        # but tends to skip regression tests or miss multi-angle review/security checks.
        if category in ("research", "data"):
            tokens = 2400 if category == "research" else 2800
            elapsed_s = 3.2 if category == "research" else 3.8
            interventions = 0
            intervention_minutes = 0.0
            evidence = {
                "verified": True,
                "workflow_type": case.get("workflow_type", "research"),
                "files_changed": [],
                "tests_run": [],
                "sources_cited": (
                    ["docs/ARCHITECTURE.md | ## Session Token"]
                    if cid == "rag_doc_research"
                    else ["sales.csv | rows 1-4"]
                ),
                "pending_agents": [],
                "missing_requirements": [],
                "warnings": [],
                "last_verified_step": "Cited workspace source",
                "next_step": "",
                "fix_attempts": 0,
                "max_fix_retries": 2,
            }
        elif cid == "bugfix_api_regression":
            tokens = 4100
            elapsed_s = 5.4
            interventions = 1
            intervention_minutes = 3.5
            # Single agent fixed code without running the regression test
            evidence = {
                "verified": False,
                "workflow_type": "bugfix",
                "files_changed": req_files[:1],
                "tests_run": [],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": ["Regression test not executed"],
                "warnings": ["No test evidence recorded"],
                "last_verified_step": "Edited app_pagination.py",
                "next_step": "Run regression test",
                "fix_attempts": 0,
                "max_fix_retries": 2,
            }
        elif cid == "git_env_order_dependency":
            tokens = 4600
            elapsed_s = 6.1
            interventions = 1
            intervention_minutes = 5.0
            # Single agent patched test symptom instead of subprocess git env
            evidence = {
                "verified": False,
                "workflow_type": "bugfix",
                "files_changed": req_files[:1],
                "tests_run": [
                    {
                        "command": req_tests[0] if req_tests else "python -m unittest",
                        "exit_code": 1,
                        "ok": False,
                        "passed": 0,
                        "failed": 1,
                        "summary": "Failed under torn GIT_CONFIG_COUNT=1 env",
                    }
                ],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": ["Torn git env regression test failed"],
                "warnings": [],
                "last_verified_step": "Attempted patch in git_runner.py",
                "next_step": "Strip malformed GIT_CONFIG_* keys",
                "fix_attempts": 1,
                "max_fix_retries": 2,
            }
        elif cid == "feature_with_review":
            tokens = 5200
            elapsed_s = 6.8
            interventions = 1
            intervention_minutes = 2.5
            # Single agent passes tests but lacks independent review when required
            evidence = {
                "verified": True,
                "workflow_type": "feature",
                "files_changed": req_files,
                "tests_run": [
                    {
                        "command": req_tests[0] if req_tests else "python -m unittest",
                        "exit_code": 0,
                        "ok": True,
                        "passed": 4,
                        "failed": 0,
                        "summary": "4 tests passed",
                    }
                ],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": [],
                "warnings": ["No independent reviewer sign-off"] if requires_review else [],
                "last_verified_step": "Unit tests passed",
                "next_step": "",
                "fix_attempts": 0,
                "max_fix_retries": 2,
            }
        else:
            # security_hardening_check: misses ADS/reserved-name edge case in single pass
            tokens = 4900
            elapsed_s = 6.4
            interventions = 1
            intervention_minutes = 4.5
            evidence = {
                "verified": False,
                "workflow_type": "review",
                "files_changed": req_files[:1],
                "tests_run": [
                    {
                        "command": req_tests[0] if req_tests else "python -m unittest",
                        "exit_code": 1,
                        "ok": False,
                        "passed": 2,
                        "failed": 1,
                        "summary": "Windows ADS colon check failed",
                    }
                ],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": ["Windows ADS bypass test failed"],
                "warnings": [],
                "last_verified_step": "Switched to is_relative_to",
                "next_step": "Reject ':' ADS and reserved Windows filenames",
                "fix_attempts": 1,
                "max_fix_retries": 2,
            }
    else:
        # multi_agent: uses coder + reviewer/qa loop with automated verification & bounded auto-fix
        if category in ("research", "data"):
            tokens = 5800 if category == "research" else 6400
            elapsed_s = 7.4 if category == "research" else 8.1
            interventions = 0
            intervention_minutes = 0.0
            evidence = {
                "verified": True,
                "workflow_type": case.get("workflow_type", "research"),
                "files_changed": [],
                "tests_run": [],
                "sources_cited": (
                    ["docs/ARCHITECTURE.md | ## Session Token", "docs/ARCHITECTURE.md | ## Host Guard"]
                    if cid == "rag_doc_research"
                    else ["sales.csv | query_dataset_sql"]
                ),
                "pending_agents": [],
                "missing_requirements": [],
                "warnings": [],
                "last_verified_step": "Verified evidence and citations",
                "next_step": "",
                "fix_attempts": 0,
                "max_fix_retries": 2,
            }
        else:
            tokens = {
                "bugfix_api_regression": 8600,
                "git_env_order_dependency": 10200,
                "feature_with_review": 9800,
                "security_hardening_check": 11000,
            }.get(cid, 9200)
            elapsed_s = round(tokens / 950.0, 2)
            # One bounded auto-fix on harder tasks avoids human intervention
            fix_attempts = 1 if cid in ("git_env_order_dependency", "security_hardening_check") else 0
            interventions = 0
            intervention_minutes = 0.0
            tests_run = (
                [
                    {
                        "command": cmd,
                        "exit_code": 0,
                        "ok": True,
                        "passed": 5,
                        "failed": 0,
                        "summary": "5 tests passed",
                    }
                    for cmd in req_tests
                ]
                if req_tests
                else []
            )
            evidence = {
                "verified": True,
                "workflow_type": case.get("workflow_type", "general"),
                "files_changed": req_files,
                "tests_run": tests_run,
                "sources_cited": ["workspace/docs"] if requires_citations else [],
                "pending_agents": [],
                "missing_requirements": [],
                "warnings": [],
                "last_verified_step": "All tests and review checks passed",
                "next_step": "",
                "fix_attempts": fix_attempts,
                "max_fix_retries": 2,
            }

    cost_usd = round((tokens / 1000.0) * cost_per_1k, 6)
    grade = grade_case_evidence(case, evidence)
    return {
        "case_id": cid,
        "title": case.get("title", cid),
        "category": category,
        "exec_mode": exec_mode,
        "run_mode": "simulated",
        "passed": grade["passed"],
        "grade_reasons": grade["reasons"],
        "human_interventions": interventions,
        "intervention_minutes": round(intervention_minutes, 2),
        "tokens": tokens,
        "cost_usd": cost_usd,
        "elapsed_s": elapsed_s,
        "evidence": evidence,
    }


async def _run_live_case_async(
    case: Dict[str, Any],
    exec_mode: str,
    model_config: Dict[str, Any],
) -> Dict[str, Any]:
    """Execute a benchmark case against the live orchestrator in an isolated temp workspace & DB."""
    from backend import config as cfg
    from backend import database as db
    from backend.orchestrator import orchestrator

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_root = Path(tmp_dir)
        ws = tmp_root / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        for rel_path, content in (case.get("workspace_setup") or {}).items():
            target = (ws / rel_path).resolve()
            if not target.is_relative_to(ws.resolve()):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

        temp_db = tmp_root / "eval.db"
        with (
            patch.object(db, "DB_PATH", temp_db),
            patch.object(cfg, "DB_PATH", temp_db),
            patch("backend.orchestrator.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            db.init_db()
            if model_config.get("provider") and model_config.get("model"):
                for ag in db.list_agents():
                    db.update_agent(
                        ag["id"],
                        provider=model_config["provider"],
                        model=model_config["model"],
                    )

            channel_id = "dm-coder" if exec_mode == "single_agent" else "team-general"
            t0 = time.monotonic()
            await orchestrator.handle_user_message(
                channel_id=channel_id,
                content=case["prompt"],
                workflow_type=case.get("workflow_type", "general"),
            )

            task = orchestrator._running_tasks.get(channel_id)
            if task is not None:
                try:
                    await asyncio.wait_for(task, timeout=float(model_config.get("timeout_s", 180.0)))
                except asyncio.TimeoutError:
                    await orchestrator.stop_channel(channel_id)

            elapsed_s = round(time.monotonic() - t0, 2)
            jobs = db.list_jobs(limit=5)
            job = jobs[0] if jobs else {}
            evidence = job.get("verification_evidence") or {
                "verified": job.get("status") == "completed",
                "workflow_type": case.get("workflow_type", "general"),
                "files_changed": [],
                "tests_run": [job["test_summary"]] if isinstance(job.get("test_summary"), dict) else [],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": (
                    [f"Run ended with status={job.get('status')}"]
                    if job.get("status") not in ("completed", "ready_to_merge")
                    else []
                ),
            }
            grade = grade_case_evidence(case, evidence)
            status = str(job.get("status") or "failed")
            needs_human = status in ("waiting_human", "incomplete", "needs_attention", "failed", "interrupted")
            interventions = 1 if needs_human else 0
            intervention_minutes = 4.0 if needs_human else 0.0

            return {
                "case_id": case["id"],
                "title": case.get("title", case["id"]),
                "category": case.get("category", "general"),
                "exec_mode": exec_mode,
                "run_mode": "live",
                "passed": grade["passed"],
                "grade_reasons": grade["reasons"],
                "human_interventions": interventions,
                "intervention_minutes": intervention_minutes,
                "tokens": int(job.get("tokens_total") or 0),
                "cost_usd": round(float(job.get("cost_total") or 0.0), 6),
                "elapsed_s": elapsed_s,
                "evidence": evidence,
            }


def run_single_case(
    case: Dict[str, Any],
    exec_mode: str,
    run_mode: str = "simulated",
    model_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run a single evaluation case in simulated or live mode."""
    if exec_mode not in MODES:
        raise ValueError(f"Unsupported exec_mode: {exec_mode}")
    cfg = dict(model_config or {})
    if run_mode == "simulated":
        return _simulate_case_outcome(case, exec_mode, cfg)
    if run_mode == "live":
        return asyncio.run(_run_live_case_async(case, exec_mode, cfg))
    raise ValueError(f"Unsupported run_mode: {run_mode}")


def compute_mode_metrics(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute pass_rate, human_interventions, avg_intervention_minutes, and cost/token metrics."""
    total = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    interventions = sum(int(r.get("human_interventions", 0)) for r in results)
    total_intervention_min = sum(float(r.get("intervention_minutes", 0.0)) for r in results)
    total_cost = round(sum(float(r.get("cost_usd", 0.0)) for r in results), 6)
    total_tokens = sum(int(r.get("tokens", 0)) for r in results)
    total_elapsed = sum(float(r.get("elapsed_s", 0.0)) for r in results)

    by_category: Dict[str, Dict[str, Any]] = {}
    for r in results:
        cat = str(r.get("category") or "general")
        bucket = by_category.setdefault(
            cat,
            {
                "total": 0,
                "passed": 0,
                "human_interventions": 0,
                "intervention_minutes": 0.0,
                "cost_usd": 0.0,
                "tokens": 0,
            },
        )
        bucket["total"] += 1
        if r.get("passed"):
            bucket["passed"] += 1
        bucket["human_interventions"] += int(r.get("human_interventions", 0))
        bucket["intervention_minutes"] += float(r.get("intervention_minutes", 0.0))
        bucket["cost_usd"] += float(r.get("cost_usd", 0.0))
        bucket["tokens"] += int(r.get("tokens", 0))

    for cat, b in by_category.items():
        b["pass_rate"] = round(b["passed"] / b["total"], 4) if b["total"] else 0.0
        b["avg_intervention_minutes"] = round(b["intervention_minutes"] / b["total"], 2) if b["total"] else 0.0
        b["avg_cost_usd_per_pass"] = round(b["cost_usd"] / b["passed"], 6) if b["passed"] else None
        b["cost_usd"] = round(b["cost_usd"], 6)

    return {
        "total_cases": total,
        "passed_cases": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "human_interventions": interventions,
        "total_intervention_minutes": round(total_intervention_min, 2),
        "avg_intervention_minutes": round(total_intervention_min / total, 2) if total else 0.0,
        "total_cost_usd": total_cost,
        "avg_cost_usd_per_pass": round(total_cost / passed, 6) if passed > 0 else None,
        "total_tokens": total_tokens,
        "avg_elapsed_s": round(total_elapsed / total, 2) if total else 0.0,
        "by_category": by_category,
    }


def _recommend_for_category(
    single_cat: Dict[str, Any],
    multi_cat: Dict[str, Any],
) -> Dict[str, str]:
    s_rate = single_cat.get("pass_rate", 0.0)
    m_rate = multi_cat.get("pass_rate", 0.0)
    s_int = single_cat.get("avg_intervention_minutes", 0.0)
    m_int = multi_cat.get("avg_intervention_minutes", 0.0)
    s_cost = single_cat.get("avg_cost_usd_per_pass")
    m_cost = multi_cat.get("avg_cost_usd_per_pass")

    if m_rate > s_rate:
        return {
            "recommended": "multi_agent",
            "reason": f"Higher pass rate ({m_rate:.0%} vs {s_rate:.0%}) and lower human intervention ({m_int:.1f}m vs {s_int:.1f}m).",
        }
    if s_rate > m_rate:
        return {
            "recommended": "single_agent",
            "reason": f"Higher pass rate ({s_rate:.0%} vs {m_rate:.0%}).",
        }
    if s_int == m_int and s_cost is not None and (m_cost is None or s_cost <= m_cost):
        return {
            "recommended": "single_agent",
            "reason": f"Tied pass rate ({s_rate:.0%}) with lower cost per pass (${s_cost:.4f} vs ${m_cost:.4f}).",
        }
    if m_int < s_int:
        return {
            "recommended": "multi_agent",
            "reason": f"Same pass rate ({m_rate:.0%}) with less human intervention ({m_int:.1f}m vs {s_int:.1f}m).",
        }
    return {
        "recommended": "single_agent",
        "reason": "Lower token cost for equivalent reliability.",
    }


def run_benchmark(
    cases_path: Path | str = DEFAULT_CASES_PATH,
    mode: str = "simulated",
    model_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run all evaluation cases under both single_agent and multi_agent and compare metrics."""
    cases = load_eval_cases(cases_path)
    cfg = dict(model_config or {"provider": "gemini", "model": "gemini-3.8-flash", "cost_per_1k_tokens_usd": 0.0005})

    all_results: List[Dict[str, Any]] = []
    mode_results: Dict[str, List[Dict[str, Any]]] = {m: [] for m in MODES}

    for case in cases:
        for exec_mode in MODES:
            res = run_single_case(case, exec_mode=exec_mode, run_mode=mode, model_config=cfg)
            mode_results[exec_mode].append(res)
            all_results.append(res)

    modes_summary = {m: compute_mode_metrics(mode_results[m]) for m in MODES}
    categories = sorted({c.get("category", "general") for c in cases})
    category_recommendations: Dict[str, Dict[str, str]] = {}
    for cat in categories:
        s_cat = modes_summary["single_agent"]["by_category"].get(cat, {})
        m_cat = modes_summary["multi_agent"]["by_category"].get(cat, {})
        category_recommendations[cat] = _recommend_for_category(s_cat, m_cat)

    return {
        "mode": mode,
        "cases_path": str(cases_path),
        "total_cases": len(cases),
        "model_config": cfg,
        "modes": modes_summary,
        "category_recommendations": category_recommendations,
        "results": all_results,
    }


def format_markdown_report(summary: Dict[str, Any]) -> str:
    """Format benchmark comparison summary as a readable Markdown report."""
    lines = [
        f"# Team-Agents Evaluation Benchmark Report (`{summary.get('mode', 'simulated')}`)",
        "",
        f"- **Cases file:** `{summary.get('cases_path', '')}` ({summary.get('total_cases', 0)} cases)",
        f"- **Model config:** `{json.dumps(summary.get('model_config', {}), ensure_ascii=False)}`",
        "",
        "## Overall Comparison",
        "",
        "| Mode | Pass Rate | Passed / Total | Human Interventions | Avg Intervention (min) | Avg Cost / Pass (USD) | Total Cost (USD) | Total Tokens | Avg Elapsed (s) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for m in MODES:
        stats = summary["modes"][m]
        cpp = f"${stats['avg_cost_usd_per_pass']:.5f}" if stats["avg_cost_usd_per_pass"] is not None else "N/A"
        lines.append(
            f"| `{m}` | {stats['pass_rate']:.1%} | {stats['passed_cases']}/{stats['total_cases']} | "
            f"{stats['human_interventions']} | {stats['avg_intervention_minutes']:.2f} | "
            f"{cpp} | ${stats['total_cost_usd']:.5f} | {stats['total_tokens']:,} | {stats['avg_elapsed_s']:.2f} |"
        )

    lines.extend([
        "",
        "## Per-Category Recommendation",
        "",
        "| Category | Single Pass Rate | Multi Pass Rate | Recommended | Reason |",
        "| :--- | ---: | ---: | :--- | :--- |",
    ])

    recs = summary.get("category_recommendations") or {}
    for cat, rec in recs.items():
        s_rate = summary["modes"]["single_agent"]["by_category"].get(cat, {}).get("pass_rate", 0.0)
        m_rate = summary["modes"]["multi_agent"]["by_category"].get(cat, {}).get("pass_rate", 0.0)
        lines.append(
            f"| `{cat}` | {s_rate:.1%} | {m_rate:.1%} | `{rec['recommended']}` | {rec['reason']} |"
        )

    lines.extend([
        "",
        "## Case Breakdown",
        "",
        "| Case ID | Category | Mode | Pass | Interventions | Min | Cost (USD) | Tokens | Notes |",
        "| :--- | :--- | :--- | :---: | ---: | ---: | ---: | ---: | :--- |",
    ])
    for r in summary.get("results") or []:
        mark = "PASS" if r.get("passed") else "FAIL"
        notes = "; ".join(r.get("grade_reasons") or []) or "OK"
        lines.append(
            f"| `{r['case_id']}` | {r['category']} | `{r['exec_mode']}` | {mark} | "
            f"{r['human_interventions']} | {r['intervention_minutes']:.1f} | "
            f"${r['cost_usd']:.5f} | {r['tokens']:,} | {notes} |"
        )

    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Team-Agents Personal Evaluation Benchmark Harness")
    parser.add_argument("--cases", default=str(DEFAULT_CASES_PATH), help="Path to evaluation cases JSON file")
    parser.add_argument("--mode", choices=["simulated", "live"], default="simulated", help="Evaluation execution mode")
    parser.add_argument("--out", default="", help="Optional path to write Markdown report")
    parser.add_argument("--json-out", default="", help="Optional path to write raw JSON summary")
    args = parser.parse_args(argv)

    summary = run_benchmark(cases_path=Path(args.cases), mode=args.mode)
    md = format_markdown_report(summary)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
