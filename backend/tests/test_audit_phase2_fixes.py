import asyncio
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from backend import config, database as db, llm_gateway, permission_engine, tools, worktree_manager as wt
from backend.job_worker import BackgroundJobWorker
from backend.orchestrator import TeamOrchestrator


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@local"], cwd=str(repo), check=True, capture_output=True)
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


class AuditPhase2FixesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_cfg_db_path = config.DB_PATH
        test_db = Path(self._tmpdir.name) / "test_audit_phase2.db"
        db.DB_PATH = test_db
        config.DB_PATH = test_db
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db_path
        config.DB_PATH = self._orig_cfg_db_path
        self._tmpdir.cleanup()

    # ---------------- F03: Workspace Pinning & Worktree Isolation ----------------

    def test_f03_job_pins_workspace_and_refuses_silent_fallback_when_worktree_missing(self) -> None:
        ws_a = Path(self._tmpdir.name) / "ws_a"
        ws_b = Path(self._tmpdir.name) / "ws_b"
        ws_a.mkdir()
        ws_b.mkdir()
        orch = TeamOrchestrator()

        job_pinned = db.create_job("team-general", title="Pinned A", workspace_path=str(ws_a))
        with patch("backend.orchestrator.get_workspace_dir", return_value=ws_b):
            resolved = orch._resolve_job_workspace(job_pinned)
            self.assertEqual(resolved, ws_a)

        # Missing isolated worktree MUST raise instead of falling back to ws_b
        job_lost_wt = db.create_job(
            "team-general",
            title="Lost WT",
            workspace_path=str(ws_a),
            worktree_path=str(ws_a / ".crew-worktrees" / "run-vanished"),
        )
        with patch("backend.orchestrator.get_workspace_dir", return_value=ws_b):
            with self.assertRaises(RuntimeError):
                orch._resolve_job_workspace(job_lost_wt)

    def test_f03_worktree_creation_failure_pauses_run_for_approval_instead_of_running_directly(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f03"
        _init_git_repo(repo)
        orch = TeamOrchestrator()

        async def _run():
            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=repo),
                patch("backend.orchestrator.wt.create_run_worktree", side_effect=RuntimeError("git lock")),
                patch.object(orch, "_run_conversation_turn", new=AsyncMock()) as mock_turn,
            ):
                await orch.handle_user_message("team-general", "Sửa code giúp tôi", use_worktree=True)
                mock_turn.assert_not_called()

        asyncio.run(_run())
        jobs = db.list_runs_with_steps(channel_id="team-general", limit=5)
        self.assertTrue(len(jobs) >= 1)
        latest = jobs[0]
        self.assertEqual(latest["status"], "waiting_human")
        self.assertEqual((latest.get("pending_action") or {}).get("type"), "worktree_fallback")
        self.assertEqual(latest["workspace_path"], str(repo))

        # Selecting "Dừng Run" (even if sent with decision="approve" via chat reply) MUST cancel, NEVER execute
        async def _reject_via_answer():
            with patch.object(orch, "_run_conversation_turn", new=AsyncMock()) as mock_turn2:
                cancelled = await orch.approve_run(latest["id"], decision="approve", answer="Dừng Run")
                self.assertEqual(cancelled["status"], "cancelled")
                mock_turn2.assert_not_called()

        asyncio.run(_reject_via_answer())

    def test_s02_shell_bare_approved_command_is_consumed_one_time(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_s02_shell"
        ws.mkdir()
        coder = db.get_agent("coder")
        cmd = "pip install demo-pkg"
        approved_cmds = {cmd}

        async def _run():
            ctx = tools.ToolExecutionContext(
                agent=coder,
                channel_id="team-general",
                workspace_override=ws,
                approved_commands=approved_cmds,
            )
            with patch("backend.tools.run_shell_in_dir", new=AsyncMock(return_value={"ok": True, "exit_code": 0, "stdout": "ok", "stderr": ""})):
                r1 = await ctx.execute("run_shell_command", {"command": cmd})
                self.assertTrue(r1["ok"])
                self.assertNotIn(cmd, approved_cmds)
                r2 = await ctx.execute("run_shell_command", {"command": cmd})
                self.assertEqual(r2["status"], "waiting_approval")

        asyncio.run(_run())

    def test_s03_strict_empty_tool_intersection_grants_zero_tools(self) -> None:
        ag = {"id": "coder", "role": "coder", "allowed_tools": [], "strict_allowed_tools": True}
        self.assertEqual(permission_engine.get_effective_allowed_tools(ag), set())

    # ---------------- F05: Merge SHA & Diff Digest Lock ----------------

    def test_f05_merge_rejects_when_worktree_or_base_drifts_after_review(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f05"
        _init_git_repo(repo)
        wt_info = wt.create_run_worktree(repo, "run-f05-lock")
        wt_dir = Path(wt_info["worktree_path"])
        (wt_dir / "app.py").write_text("print('v2')\n", encoding="utf-8")

        reviewed = wt.get_worktree_diff(str(wt_dir), wt_info["branch_name"])
        self.assertTrue(reviewed["base_sha"])
        self.assertTrue(reviewed["diff_digest"])

        # Modify worktree AFTER review -> merge with old digest MUST fail
        (wt_dir / "app.py").write_text("print('v2_sneaky_edit')\n", encoding="utf-8")
        with self.assertRaises(RuntimeError) as ctx:
            wt.merge_run_worktree(
                repo,
                str(wt_dir),
                wt_info["branch_name"],
                expected_base_sha=reviewed["base_sha"],
                expected_diff_digest=reviewed["diff_digest"],
            )
        self.assertIn("thay đổi", str(ctx.exception))

        # Re-review and merge with fresh base_sha + diff_digest -> succeeds
        reviewed2 = wt.get_worktree_diff(str(wt_dir), wt_info["branch_name"])
        # Advance base repo with another commit -> old base_sha MUST fail
        (repo / "other.txt").write_text("base moved\n", encoding="utf-8")
        subprocess.run(["git", "add", "other.txt"], cwd=str(repo), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "base advance"], cwd=str(repo), check=True, capture_output=True)
        with self.assertRaises(RuntimeError) as ctx_base:
            wt.merge_run_worktree(
                repo,
                str(wt_dir),
                wt_info["branch_name"],
                expected_base_sha=reviewed2["base_sha"],
                expected_diff_digest=reviewed2["diff_digest"],
            )
        self.assertIn("Nhánh đích", str(ctx_base.exception))

        # Cleanup worktree before teardown
        wt.discard_run_worktree(repo, str(wt_dir), wt_info["branch_name"])

    # ---------------- F06: Concurrent Channel Serialization ----------------

    def test_f06_concurrent_messages_same_channel_are_serialized_with_single_owner(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_f06"
        ws.mkdir()
        orch = TeamOrchestrator()
        active_inside = 0
        max_concurrent = 0

        async def _slow_turn(**kwargs):
            await asyncio.sleep(0.05)

        async def _run():
            nonlocal active_inside, max_concurrent
            orig_create = db.create_job

            def _tracked_create(*args, **kwargs):
                nonlocal active_inside, max_concurrent
                active_inside += 1
                max_concurrent = max(max_concurrent, active_inside)
                try:
                    return orig_create(*args, **kwargs)
                finally:
                    active_inside -= 1

            with (
                patch("backend.orchestrator.get_workspace_dir", return_value=ws),
                patch.object(db, "create_job", side_effect=_tracked_create),
                patch.object(orch, "_run_conversation_turn", side_effect=_slow_turn),
            ):
                await asyncio.gather(
                    orch.handle_user_message("team-general", "Msg 1"),
                    orch.handle_user_message("team-general", "Msg 2"),
                )
                task = orch._running_tasks.get("team-general")
                if task:
                    await task

        asyncio.run(_run())
        self.assertEqual(max_concurrent, 1)

    # ---------------- F07: Background Job Business Failure Status ----------------

    def test_f07_bg_worker_marks_ok_false_result_as_failed(self) -> None:
        async def _run():
            worker = BackgroundJobWorker()

            async def _failing_test_handler(job_data, report_progress):
                await report_progress(50, "running tests")
                return {"ok": False, "summary": "2/5 tests failed"}

            worker.register_handler("run_tests", _failing_test_handler)
            await worker.start()
            try:
                queued = await worker.enqueue("run_tests", "Failing test suite")
                for _ in range(40):
                    cur = db.get_bg_job(queued["id"])
                    if cur and cur["status"] in {"completed", "failed"}:
                        return cur
                    await asyncio.sleep(0.05)
                return db.get_bg_job(queued["id"])
            finally:
                await worker.stop()

        finished = asyncio.run(_run())
        self.assertIsNotNone(finished)
        self.assertEqual(finished["status"], "failed")
        self.assertIn("2/5 tests failed", finished["error_message"])
        self.assertEqual(finished["result"].get("ok"), False)

    # ---------------- S02: Digest-Bound & One-Time Consumed Approvals ----------------

    def test_s02_script_edit_or_http_body_change_invalidates_approval_and_key_consumed_once(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_s02"
        ws.mkdir()
        script = ws / "analyze.py"
        script.write_text("print('safe')\n", encoding="utf-8")
        coder = db.get_agent("coder")

        d1 = permission_engine.evaluate_tool_permission(
            coder, "run_data_script", {"script_path": "analyze.py"}, workspace_override=ws
        )
        self.assertEqual(d1.decision, "require_approval")

        # Tamper script content after approval -> old approval key MUST NOT match
        script.write_text("print('tampered')\n", encoding="utf-8")
        d2 = permission_engine.evaluate_tool_permission(
            coder,
            "run_data_script",
            {"script_path": "analyze.py"},
            approved_actions={d1.approval_key},
            workspace_override=ws,
        )
        self.assertEqual(d2.decision, "require_approval")
        self.assertNotEqual(d1.approval_key, d2.approval_key)

        # HTTP request: changing body or URL path invalidates approval
        h1 = permission_engine.evaluate_tool_permission(
            coder, "http_request", {"method": "POST", "url": "https://api.example.com/a", "body": {"x": 1}}
        )
        self.assertEqual(h1.decision, "require_approval")
        h2 = permission_engine.evaluate_tool_permission(
            coder,
            "http_request",
            {"method": "POST", "url": "https://api.example.com/a", "body": {"x": 2}},
            approved_actions={h1.approval_key},
        )
        self.assertEqual(h2.decision, "require_approval")

        # One-time consumption in ToolExecutionContext
        async def _run_once():
            (ws / "victim.txt").write_text("bye", encoding="utf-8")
            approved = {"delete_file:victim.txt"}
            ctx = tools.ToolExecutionContext(
                agent=coder,
                channel_id="team-general",
                workspace_override=ws,
                approved_actions=approved,
            )
            r1 = await ctx.execute("delete_file", {"path": "victim.txt"})
            self.assertTrue(r1["ok"])
            self.assertNotIn("delete_file:victim.txt", approved)
            # Re-creating and trying to delete again MUST require fresh approval
            (ws / "victim.txt").write_text("recreated", encoding="utf-8")
            r2 = await ctx.execute("delete_file", {"path": "victim.txt"})
            self.assertEqual(r2["status"], "waiting_approval")

        asyncio.run(_run_once())

    # ---------------- S03: Least-Privilege Delegation in ask_teammate ----------------

    def test_s03_ask_teammate_intersects_tools_and_does_not_inherit_parent_approvals(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_s03"
        ws.mkdir()
        orch = TeamOrchestrator()
        # Read-only requester trying to delegate to Coder (who normally has write_file & run_shell_command)
        read_only_req = {
            "id": "reviewer",
            "name": "Bình",
            "role": "reviewer",
            "role_title": "Reviewer",
            "allowed_tools": ["read_file", "list_files", "ask_teammate"],
        }
        parent_ctx = tools.ToolExecutionContext(
            agent=read_only_req,
            channel_id="team-general",
            workspace_override=ws,
            approved_commands={"echo hi"},
            approved_actions={"delete_file:secret.txt"},
        )
        captured: dict = {}

        async def _fake_invoke(target_ag, sys_prompt, history, nested_ctx, is_group=False):
            captured["target_tools"] = permission_engine.get_effective_allowed_tools(
                target_ag, nested_ctx.task_contract
            )
            captured["approved_actions"] = set(nested_ctx.approved_actions)
            captured["approved_commands"] = set(nested_ctx.approved_commands)
            return llm_gateway.LLMResult(text="ok", provider="ollama", model="qwen2.5:3b")

        async def _run():
            with patch("backend.orchestrator.invoke_agent_llm", side_effect=_fake_invoke):
                await orch._ask_teammate_internal(
                    "coder",
                    "Hãy chạy shell và xóa file",
                    read_only_req,
                    "team-general",
                    "Sếp",
                    workspace_override=ws,
                    parent_ctx=parent_ctx,
                )

        asyncio.run(_run())
        self.assertNotIn("write_file", captured["target_tools"])
        self.assertNotIn("run_shell_command", captured["target_tools"])
        self.assertNotIn("delete_file", captured["target_tools"])
        self.assertNotIn("ask_teammate", captured["target_tools"])
        self.assertEqual(captured["approved_actions"], set())
        self.assertEqual(captured["approved_commands"], set())


if __name__ == "__main__":
    unittest.main()
