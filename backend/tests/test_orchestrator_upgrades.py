import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch

from backend import config
from backend import database as db
from backend import worktree_manager as wt
from backend.llm_gateway import LLMResult
from backend.orchestrator import orchestrator


def _create_sample_git_repo(repo: Path, passing_test: bool = True) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "calc.py").write_text(
        "def add(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    tests_dir = repo / "tests"
    tests_dir.mkdir(exist_ok=True)
    expected = "3" if passing_test else "999"
    (tests_dir / "test_calc.py").write_text(
        "import unittest\n"
        "from calc import add\n\n"
        "class TestCalc(unittest.TestCase):\n"
        "    def test_add(self):\n"
        f"        self.assertEqual(add(1, 2), {expected})\n\n"
        "if __name__ == '__main__':\n"
        "    unittest.main()\n",
        encoding="utf-8",
    )
    wt.init_git_repo(repo)
    # Commit calc.py and tests/test_calc.py so worktree starts clean
    wt._run_git(repo, ["add", "."])
    wt._run_git(
        repo,
        [
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@local",
            "commit",
            "-m",
            "chore: seed calc and tests",
        ],
    )


class OrchestratorUpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._tmp_path = Path(self._tmp_dir.name)
        self._temp_db = self._tmp_path / "test_upgrades.db"
        self._temp_env = self._tmp_path / ".env"
        self._temp_env.write_text("", encoding="utf-8")

        self._db_patch_1 = patch.object(db, "DB_PATH", self._temp_db)
        self._db_patch_2 = patch.object(config, "DB_PATH", self._temp_db)
        self._env_patch = patch.object(config, "ENV_PATH", self._temp_env)
        self._db_patch_1.start()
        self._db_patch_2.start()
        self._env_patch.start()
        db.init_db()

        orchestrator._running_tasks.clear()
        orchestrator._active_jobs.clear()
        orchestrator._cancel_flags.clear()

    def tearDown(self) -> None:
        orchestrator._running_tasks.clear()
        orchestrator._active_jobs.clear()
        orchestrator._cancel_flags.clear()
        self._env_patch.stop()
        self._db_patch_2.stop()
        self._db_patch_1.stop()
        self._tmp_dir.cleanup()

    def test_db_schema_migration_and_settings(self) -> None:
        settings = db.get_all_settings()
        self.assertEqual(settings["max_fix_retries"], 2)

        # Simulate legacy table without verification_evidence_json
        legacy_db = self._tmp_path / "legacy.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.execute(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                current_agent_id TEXT,
                question TEXT NOT NULL DEFAULT '',
                answer TEXT NOT NULL DEFAULT '',
                turns_completed INTEGER NOT NULL DEFAULT 0,
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()

        with patch.object(db, "DB_PATH", legacy_db), patch.object(config, "DB_PATH", legacy_db):
            db.init_db()
            c_check = sqlite3.connect(str(legacy_db))
            try:
                cols = {
                    r[1]
                    for r in c_check.execute("PRAGMA table_info(jobs)").fetchall()
                }
            finally:
                c_check.close()
            self.assertIn("verification_evidence_json", cols)
            job = db.create_job("team-general", title="Legacy test")
            self.assertEqual(job["verification_evidence"], {})
            ev = {
                "verified": True,
                "workflow_type": "bugfix",
                "files_changed": ["calc.py"],
                "tests_run": [],
                "sources_cited": [],
                "pending_agents": [],
                "missing_requirements": [],
                "warnings": [],
                "last_verified_step": "done",
                "next_step": "",
                "next_agent_id": None,
                "fix_attempts": 0,
                "max_fix_retries": 2,
            }
            updated = db.update_job(job["id"], verification_evidence=ev)
            self.assertIsNotNone(updated)
            self.assertEqual(updated["verification_evidence"]["files_changed"], ["calc.py"])
            self.assertTrue(updated["verification_evidence"]["verified"])

    def test_upgrade1_failing_test_blocks_ready_to_merge(self) -> None:
        repo = self._tmp_path / "repo_fail"
        _create_sample_git_repo(repo, passing_test=False)
        db.update_settings({"max_fix_retries": 0, "max_chain_turns": 2})

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            if agent["id"] == "coder":
                await tool_ctx.execute("read_file", {"path": "calc.py"})
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": "def add(a: int, b: int) -> int:\n    return a + b + 1\n",
                        "summary": "Broken edit",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text="Đã sửa calc.py và chạy test.", provider="gemini", model="mock")
            return LLMResult(text="Đã ghi nhận.", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        jobs = db.list_runs_with_steps("team-general", limit=5)
        self.assertTrue(jobs)
        job = jobs[0]
        self.assertEqual(job["status"], "needs_attention")
        self.assertNotIn(job["status"], ("ready_to_merge", "completed"))
        ev = job["verification_evidence"]
        self.assertFalse(ev["verified"])
        self.assertIn("calc.py", ev["files_changed"])
        self.assertEqual(len(ev["tests_run"]), 1)
        self.assertFalse(ev["tests_run"][0]["ok"])
        self.assertNotEqual(ev["tests_run"][0]["exit_code"], 0)
        self.assertTrue(any("Kiểm thử thất bại" in m for m in ev["missing_requirements"]))

    def test_upgrade1_max_turns_with_pending_reviewer_marks_incomplete(self) -> None:
        repo = self._tmp_path / "repo_incomplete"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 1, "max_fix_retries": 2})

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            await tool_ctx.execute(
                "write_file",
                {
                    "path": "calc.py",
                    "content": "def add(a: int, b: int) -> int:\n    return a + b\n# updated\n",
                    "summary": "Update calc",
                },
            )
            await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
            return LLMResult(
                text="Đã xong phần code và test pass. Nhờ @Bình review giúp!",
                provider="gemini",
                model="mock",
            )

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên cập nhật calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["stage"], "needs_attention")
        ev = job["verification_evidence"]
        self.assertFalse(ev["verified"])
        self.assertIn("Bình", ev["pending_agents"])
        self.assertEqual(ev["next_agent_id"], "reviewer")
        self.assertTrue(any(s["status"] == "warning" for s in job["steps"]))

    def test_upgrade1_passing_test_with_diff_unlocks_ready_to_merge(self) -> None:
        repo = self._tmp_path / "repo_pass"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 2, "max_fix_retries": 2})

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            if agent["id"] == "coder":
                await tool_ctx.execute("read_file", {"path": "calc.py"})
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": "def add(a: int, b: int) -> int:\n    \"\"\"Add two ints.\"\"\"\n    return a + b\n",
                        "summary": "Add docstring",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text="Đã sửa và test đạt.", provider="gemini", model="mock")
            return LLMResult(text="Đã kiểm tra.", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên thêm docstring cho calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "ready_to_merge")
        self.assertEqual(job["stage"], "verifying")
        ev = job["verification_evidence"]
        self.assertTrue(ev["verified"])
        self.assertIn("calc.py", ev["files_changed"])
        self.assertTrue(ev["tests_run"] and ev["tests_run"][-1]["ok"])
        self.assertIn("calc.py", ev["sources_cited"])

    def test_upgrade1_research_requires_source_evidence(self) -> None:
        repo = self._tmp_path / "repo_research"
        _create_sample_git_repo(repo, passing_test=True)
        (repo / "README.md").write_text("# Spec\nArchitecture overview.\n", encoding="utf-8")

        # 1) Research with NO read/RAG tools -> needs_attention
        async def llm_no_sources(agent, sys_prompt, history, tool_ctx, is_group=True):
            return LLMResult(text="Kết luận nghiên cứu không đọc file.", provider="gemini", model="mock")

        async def _run_no_sources():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=llm_no_sources),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@An nghiên cứu kiến trúc dự án",
                    workflow_type="research",
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run_no_sources())
        job1 = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job1["status"], "needs_attention")
        self.assertFalse(job1["verification_evidence"]["verified"])
        self.assertEqual(job1["verification_evidence"]["sources_cited"], [])

        # 2) Research WITH read_file -> completed with sources_cited
        async def llm_with_sources(agent, sys_prompt, history, tool_ctx, is_group=True):
            await tool_ctx.execute("read_file", {"path": "README.md"})
            return LLMResult(text="Đã phân tích dựa trên README.md.", provider="gemini", model="mock")

        async def _run_with_sources():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=llm_with_sources),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@An đọc spec và tóm tắt",
                    workflow_type="research",
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run_with_sources())
        job2 = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job2["status"], "completed")
        self.assertTrue(job2["verification_evidence"]["verified"])
        self.assertIn("README.md", job2["verification_evidence"]["sources_cited"])

    def test_upgrade1_untested_code_edit_blocked_when_tests_exist(self) -> None:
        repo = self._tmp_path / "repo_untested"
        _create_sample_git_repo(repo, passing_test=True)

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            await tool_ctx.execute(
                "write_file",
                {
                    "path": "calc.py",
                    "content": "def add(a: int, b: int) -> int:\n    return a + b + 0\n",
                    "summary": "Edit without running tests",
                },
            )
            return LLMResult(text="Đã sửa xong!", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "needs_attention")
        self.assertFalse(job["verification_evidence"]["verified"])
        self.assertTrue(
            any("chưa chạy kiểm thử" in m for m in job["verification_evidence"]["missing_requirements"])
        )

    def test_upgrade2_bounded_fix_retry_preserves_diff_and_passes(self) -> None:
        repo = self._tmp_path / "repo_retry"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 5, "max_fix_retries": 2})

        coder_calls: List[str] = []

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            if agent["id"] == "coder":
                coder_calls.append(sys_prompt)
                attempt_idx = len(coder_calls)
                if attempt_idx == 1:
                    # Attempt 1: make a valid change in helper.py AND a buggy change in calc.py -> test fails
                    await tool_ctx.execute(
                        "write_file",
                        {
                            "path": "helper.py",
                            "content": "VALUE = 42\n",
                            "summary": "Add helper module",
                        },
                    )
                    await tool_ctx.execute(
                        "write_file",
                        {
                            "path": "calc.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a - b\n",
                            "summary": "Buggy add",
                        },
                    )
                    await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                    return LLMResult(text="Đã thử sửa calc.py.", provider="gemini", model="mock")
                else:
                    # Attempt 2: verify fix_context was injected and helper.py diff is preserved
                    self.assertIn("NGỮ CẢNH SỬA LẠI", sys_prompt)
                    self.assertIn("helper.py", sys_prompt)
                    await tool_ctx.execute(
                        "write_file",
                        {
                            "path": "calc.py",
                            "content": "def add(a: int, b: int) -> int:\n    return a + b\n",
                            "summary": "Fix add",
                        },
                    )
                    await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                    return LLMResult(text="Đã sửa lại add và test pass.", provider="gemini", model="mock")
            return LLMResult(text="Review OK.", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa hàm add",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        self.assertEqual(len(coder_calls), 2)
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "ready_to_merge")
        ev = job["verification_evidence"]
        self.assertTrue(ev["verified"])
        self.assertEqual(ev["fix_attempts"], 1)
        self.assertIn("helper.py", ev["files_changed"])
        self.assertIn("calc.py", ev["files_changed"])
        self.assertTrue(any(s["step_type"] == "retry" for s in job["steps"]))

        # Verify diff in worktree still contains BOTH helper.py and calc.py
        diff = wt.get_worktree_diff(job["worktree_path"], job["branch_name"])
        diff_paths = {f["path"] for f in diff["files"]}
        self.assertIn("helper.py", diff_paths)

    def test_upgrade2_max_fix_retries_cap_stops_cleanly(self) -> None:
        repo = self._tmp_path / "repo_cap"
        _create_sample_git_repo(repo, passing_test=False)
        db.update_settings({"max_chain_turns": 6, "max_fix_retries": 2})

        coder_count = 0

        async def always_fail_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            nonlocal coder_count
            if agent["id"] == "coder":
                coder_count += 1
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": f"def add(a: int, b: int) -> int:\n    return a + b + {coder_count}\n",
                        "summary": "Attempt edit",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text=f"Attempt {coder_count} failed.", provider="gemini", model="mock")
            return LLMResult(text="Done.", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=always_fail_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        # Initial run + 2 retries = 3 coder turns total
        self.assertEqual(coder_count, 3)
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "needs_attention")
        ev = job["verification_evidence"]
        self.assertFalse(ev["verified"])
        self.assertEqual(ev["fix_attempts"], 2)
        self.assertEqual(ev["max_fix_retries"], 2)

    def test_upgrade2_reviewer_rework_requeues_coder_and_reviewer(self) -> None:
        repo = self._tmp_path / "repo_rev"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 6, "max_fix_retries": 2})

        sequence: List[str] = []
        coder_turns = 0
        reviewer_turns = 0

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            nonlocal coder_turns, reviewer_turns
            sequence.append(agent["id"])
            if agent["id"] == "coder":
                coder_turns += 1
                code_body = (
                    "def add(a: int, b: int) -> int:\n    return a + b\n"
                    if coder_turns == 1
                    else "def add(a: int, b: int) -> int:\n    \"\"\"Return sum of a and b.\"\"\"\n    return a + b\n"
                )
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": code_body,
                        "summary": "Coder edit",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text="Xong phần code. Nhờ @Bình kiểm tra.", provider="gemini", model="mock")
            if agent["id"] == "reviewer":
                reviewer_turns += 1
                if reviewer_turns == 1:
                    return LLMResult(
                        text="KHÔNG ĐẠT: @Kiên cần thêm docstring rõ ràng cho hàm add.",
                        provider="gemini",
                        model="mock",
                    )
                return LLMResult(text="ĐẠT: Code sạch và test pass.", provider="gemini", model="mock")
            return LLMResult(text="OK", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        self.assertEqual(sequence, ["coder", "reviewer", "coder", "reviewer"])
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "ready_to_merge")
        self.assertEqual(job["verification_evidence"]["fix_attempts"], 1)

    def test_upgrade2_smart_resume_targets_next_step(self) -> None:
        repo = self._tmp_path / "repo_resume"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 1, "max_fix_retries": 2})

        seen_agents: List[str] = []
        reviewer_histories: List[List[Dict[str, Any]]] = []

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            seen_agents.append(agent["id"])
            if agent["id"] == "coder":
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": "def add(a: int, b: int) -> int:\n    return a + b\n# v2\n",
                        "summary": "Update calc",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text="Coder xong, mời @Bình review.", provider="gemini", model="mock")
            if agent["id"] == "reviewer":
                reviewer_histories.append(list(history))
                await tool_ctx.execute("read_file", {"path": "calc.py"})
                return LLMResult(text="ĐẠT: Đã review calc.py và test đạt.", provider="gemini", model="mock")
            return LLMResult(text="OK", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task1 = orchestrator._running_tasks.get("team-general")
                if task1:
                    await task1

                incomplete_job = db.list_runs_with_steps("team-general", limit=5)[0]
                self.assertEqual(incomplete_job["status"], "incomplete")
                self.assertEqual(incomplete_job["verification_evidence"]["next_agent_id"], "reviewer")

                # Resume run: should target Reviewer directly and finish ready_to_merge
                db.update_settings({"max_chain_turns": 3})
                await orchestrator.resume_run(incomplete_job["id"], instruction="Hoàn tất bước review")
                task2 = orchestrator._running_tasks.get("team-general")
                if task2:
                    await task2

        asyncio.run(_run())
        self.assertEqual(seen_agents, ["coder", "reviewer"])
        resumed_job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(resumed_job["status"], "ready_to_merge")
        self.assertTrue(resumed_job["verification_evidence"]["verified"])
        self.assertIn("calc.py", resumed_job["verification_evidence"]["files_changed"])
        self.assertTrue(reviewer_histories)
        joined_history = "\n".join(m.get("content", "") for m in reviewer_histories[0])
        self.assertIn("Hoàn tất bước review", joined_history)
        self.assertIn("Bước đã xác minh trước đó", joined_history)

    def test_upgrade2_reviewer_rejects_on_final_max_turns(self) -> None:
        repo = self._tmp_path / "repo_rev_final_turn"
        _create_sample_git_repo(repo, passing_test=True)
        db.update_settings({"max_chain_turns": 2, "max_fix_retries": 2})

        async def fake_llm(agent, sys_prompt, history, tool_ctx, is_group=True):
            if agent["id"] == "coder":
                await tool_ctx.execute(
                    "write_file",
                    {
                        "path": "calc.py",
                        "content": "def add(a: int, b: int) -> int:\n    return a + b\n# v2\n",
                        "summary": "Coder edit",
                    },
                )
                await tool_ctx.execute("run_tests", {"custom_target": "tests/test_calc.py"})
                return LLMResult(text="Đã sửa xong và test pass. Nhờ @Bình review.", provider="gemini", model="mock")
            if agent["id"] == "reviewer":
                return LLMResult(
                    text="KHÔNG ĐẠT: @Kiên cần bổ sung xử lý edge case trước khi merge.",
                    provider="gemini",
                    model="mock",
                )
            return LLMResult(text="OK", provider="gemini", model="mock")

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.tools.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.invoke_agent_llm", side_effect=fake_llm),
            ):
                await orchestrator.handle_user_message(
                    "team-general",
                    "@Kiên sửa calc.py",
                    workflow_type="bugfix",
                    use_worktree=True,
                )
                task = orchestrator._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        job = db.list_runs_with_steps("team-general", limit=5)[0]
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["stage"], "needs_attention")
        ev = job["verification_evidence"]
        self.assertFalse(ev["verified"])
        self.assertEqual(ev["next_agent_id"], "coder")
        self.assertTrue(
            any("Reviewer yêu cầu sửa lại nhưng đã hết lượt phối hợp" in m for m in ev["missing_requirements"])
        )


if __name__ == "__main__":
    unittest.main()
