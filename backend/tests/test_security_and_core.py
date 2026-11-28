import asyncio
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import config
from backend import database as db
from backend import worktree_manager as wt
from backend.code_tools import (
    compute_file_sha256,
    edit_workspace_file_checked,
    grep_workspace,
    inspect_sqlite_readonly,
)
from backend.llm_gateway import (
    QuotaExceededError,
    _call_gemini,
    _call_openai_compat,
    _collect_vision_images,
    reserve_quota,
)
from backend.job_worker import BackgroundJobWorker
from backend.main import app
from backend.orchestrator import build_initial_task_graph, extract_mentioned_agents, orchestrator
from backend.permission_engine import (
    DEFAULT_ROLE_TOOLS,
    TOOL_CATALOG,
    evaluate_tool_permission,
    is_path_within_owned,
)
from backend.rag_service import benchmark_rag
from backend.security import SESSION_TOKEN, build_sanitized_subprocess_env
from backend.test_runner import detect_test_commands
from backend.tools import (
    AGENT_TOOLS_SPEC,
    ToolExecutionContext,
    _resolve_safe_path,
    get_gemini_tools,
    get_openai_tools,
    write_workspace_file,
)


@contextlib.contextmanager
def _patch_env(updates: Dict[str, Optional[str]]):
    """Windows-safe env patcher: saves and restores only explicitly mutated keys without clearing os.environ."""
    sentinel = object()
    saved: Dict[str, Any] = {}
    for key, value in updates.items():
        saved[key] = os.environ.get(key, sentinel)
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, orig in saved.items():
            if orig is sentinel:
                os.environ.pop(key, None)
            else:
                os.environ[key] = orig


class SecurityAndCoreAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._tmp_path = Path(self._tmp_dir.name)
        self._temp_db = self._tmp_path / "test_team_agents.db"
        self._temp_env = self._tmp_path / ".env"
        self._temp_env.write_text("", encoding="utf-8")

        self._db_patch_1 = patch.object(db, "DB_PATH", self._temp_db)
        self._db_patch_2 = patch.object(config, "DB_PATH", self._temp_db)
        self._env_patch = patch.object(config, "ENV_PATH", self._temp_env)
        self._db_patch_1.start()
        self._db_patch_2.start()
        self._env_patch.start()
        db.init_db()

        self.client = TestClient(app)

    def tearDown(self) -> None:
        self.client.close()
        self._env_patch.stop()
        self._db_patch_2.stop()
        self._db_patch_1.stop()
        self._tmp_dir.cleanup()

    # 1. Terminal WebSocket must block untrusted Origin and missing/invalid tokens
    def test_terminal_ws_rejects_untrusted_origin(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                f"/ws/terminal?token={SESSION_TOKEN}",
                headers={"Origin": "https://evil-attacker.example"},
            ):
                pass

    def test_terminal_ws_rejects_missing_token(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                "/ws/terminal",
                headers={"Origin": "http://localhost:8899"},
            ):
                pass

    def test_terminal_ws_accepts_valid_local_origin_and_token(self):
        with self.client.websocket_connect(
            f"/ws/terminal?token={SESSION_TOKEN}",
            headers={"Origin": "http://localhost:8899"},
        ) as ws:
            msg = ws.receive_json()
            self.assertEqual(msg["type"], "info")

    def test_http_rejects_cross_origin_mutating_api(self):
        res = self.client.post(
            "/api/keys",
            json={"gemini_api_key": "fake"},
            headers={"Origin": "https://evil.example", "X-Session-Token": SESSION_TOKEN},
        )
        self.assertEqual(res.status_code, 403)

    def test_http_rejects_missing_token_even_without_origin(self):
        # /api/health remains open
        h = self.client.get("/api/health")
        self.assertEqual(h.status_code, 200)

        # Sensitive GET & mutating POST without Origin/Sec-Fetch-Site must still require token
        r_get = self.client.get("/api/settings")
        self.assertEqual(r_get.status_code, 401)

        r_agents = self.client.get("/api/agents")
        self.assertEqual(r_agents.status_code, 401)

        r_post = self.client.post("/api/keys", json={"gemini_api_key": "fake"})
        self.assertEqual(r_post.status_code, 401)

        # Valid token succeeds
        r_ok = self.client.get("/api/settings", headers={"X-Session-Token": SESSION_TOKEN})
        self.assertEqual(r_ok.status_code, 200)

    def test_http_and_ws_reject_dns_rebinding_host(self):
        r_sess = self.client.get(
            "/api/auth/session",
            headers={"Host": "evil-rebind.attacker:8899"},
        )
        self.assertEqual(r_sess.status_code, 403)

        r_api = self.client.get(
            "/api/settings",
            headers={
                "Host": "evil-rebind.attacker:8899",
                "X-Session-Token": SESSION_TOKEN,
            },
        )
        self.assertEqual(r_api.status_code, 403)

        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                f"/ws/terminal?token={SESSION_TOKEN}",
                headers={"Host": "evil-rebind.attacker:8899"},
            ):
                pass

    def test_workspace_selection_blocks_root_and_internal_dirs_and_ollama_ssrf(self):
        headers = {"X-Session-Token": SESSION_TOKEN}

        for bad_path in [
            str(config.ROOT_DIR),
            str(config.ROOT_DIR / "backend"),
            str(config.ROOT_DIR / "data"),
        ]:
            res = self.client.post("/api/workspace", json={"path": bad_path}, headers=headers)
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_path}, got {res.status_code}")

        # Allowed: ROOT_DIR / "workspace"
        res_ok = self.client.post(
            "/api/workspace",
            json={"path": str(config.ROOT_DIR / "workspace")},
            headers=headers,
        )
        self.assertEqual(res_ok.status_code, 200)

        # Ollama SSRF blocked by default
        res_ssrf = self.client.post(
            "/api/keys",
            json={"ollama_base_url": "http://169.254.169.254/latest/meta-data"},
            headers=headers,
        )
        self.assertEqual(res_ssrf.status_code, 400)

    def test_terminal_ws_kill_stops_sleeping_command_immediately(self):
        ws_dir = self._tmp_path / "ws"
        ws_dir.mkdir()
        with patch("backend.terminal_ws.get_workspace_dir", return_value=ws_dir):
            with self.client.websocket_connect(
                f"/ws/terminal?token={SESSION_TOKEN}",
                headers={"Origin": "http://localhost:8899"},
            ) as ws:
                info = ws.receive_json()
                self.assertEqual(info["type"], "info")

                t0 = time.monotonic()
                sleep_cmd = f'& "{sys.executable}" -c "import time; time.sleep(60)"' if os.name == "nt" else "sleep 60"
                ws.send_json({"type": "exec", "command": sleep_cmd})
                time.sleep(0.4)
                ws.send_json({"type": "kill"})

                saw_exit = False
                for _ in range(20):
                    msg = ws.receive_json()
                    if msg.get("type") == "exit":
                        saw_exit = True
                        break
                elapsed = time.monotonic() - t0
                self.assertTrue(saw_exit, "Did not receive exit event after kill")
                self.assertLess(elapsed, 8.0, f"Kill took too long: {elapsed:.2f}s")

    def test_sanitized_subprocess_env_strips_api_keys(self):
        with _patch_env(
            {
                "GEMINI_API_KEY": "secret-gem",
                "GROQ_API_KEY": "secret-groq",
                "OPENROUTER_API_KEY": "secret-or",
                "PYTHONUTF8": "1",
                "UNLISTED_CUSTOM_VAR": "should_not_leak",
            },
        ):
            env = build_sanitized_subprocess_env()
            self.assertNotIn("GEMINI_API_KEY", env)
            self.assertNotIn("GROQ_API_KEY", env)
            self.assertNotIn("OPENROUTER_API_KEY", env)
            self.assertNotIn("UNLISTED_CUSTOM_VAR", env)
            self.assertEqual(env.get("PYTHONUTF8"), "1")

    # 2. Path containment must block sibling prefix, absolute escapes, ADS, and reserved names
    def test_path_containment_blocks_sibling_prefix_and_absolute(self):
        ws = self._tmp_path / "workspace"
        sibling = self._tmp_path / "workspace-other"
        ws.mkdir()
        sibling.mkdir()
        (sibling / "secret.txt").write_text("secret", encoding="utf-8")

        with patch("backend.tools.get_workspace_dir", return_value=ws):
            with self.assertRaises(ValueError):
                _resolve_safe_path("../workspace-other/secret.txt")
            with self.assertRaises(ValueError):
                _resolve_safe_path(str(sibling / "secret.txt"))
            with self.assertRaises(ValueError):
                _resolve_safe_path("notes.txt:hidden_stream")
            with self.assertRaises(ValueError):
                _resolve_safe_path("CON.txt")
            ok_path = _resolve_safe_path("docs/plan.md")
            self.assertTrue(ok_path.is_relative_to(ws.resolve()))

    # 3. Optimistic lock conflict detection on concurrent writes
    def test_write_file_detects_stale_mtime_conflict(self):
        ws = self._tmp_path / "workspace_mtime"
        ws.mkdir()
        with patch("backend.tools.get_workspace_dir", return_value=ws):
            m1 = write_workspace_file("shared.txt", "version 1")
            os.utime(ws / "shared.txt", (m1["updated_at"] + 5, m1["updated_at"] + 5))
            with self.assertRaises(FileExistsError):
                write_workspace_file("shared.txt", "stale overwrite", expected_mtime=m1["updated_at"])

    # 4. Atomic quota reservation prevents concurrent overshoot
    def test_atomic_quota_reservation_blocks_concurrent_race(self):
        async def _run():
            agent = {
                "id": "leader",
                "name": "TestLeader",
                "daily_token_limit": 500000,
                "daily_request_limit": 100,
            }
            fake_settings = {
                "paused": False,
                "daily_request_limit": 1,
                "daily_token_limit": 500000,
                "daily_cost_limit": 5.0,
            }
            fake_summary = {"today": {"requests": 0, "total_tokens": 0, "cost_usd": 0.0}}
            fake_ag_usage = {"requests": 0, "total_tokens": 0, "cost_usd": 0.0}

            entered = asyncio.Event()
            release = asyncio.Event()

            async def worker_1():
                async with reserve_quota(agent, "groq", "openai/gpt-oss-120b", 500):
                    entered.set()
                    await release.wait()
                    return "ok"

            async def worker_2():
                await entered.wait()
                try:
                    async with reserve_quota(agent, "groq", "openai/gpt-oss-120b", 500):
                        return "should_not_enter"
                except QuotaExceededError:
                    return "blocked"
                finally:
                    release.set()

            with (
                patch.object(db, "get_all_settings", return_value=fake_settings),
                patch.object(db, "get_usage_summary", return_value=fake_summary),
                patch.object(db, "get_agent_today_usage", return_value=fake_ag_usage),
            ):
                r1, r2 = await asyncio.gather(worker_1(), worker_2())
                self.assertEqual(r1, "ok")
                self.assertEqual(r2, "blocked")

        asyncio.run(_run())

    # 5. Pause prevents tool execution immediately
    def test_pause_blocks_tool_execution(self):
        async def _run():
            agent = {"id": "coder", "name": "Coder"}
            ctx = ToolExecutionContext(agent=agent, channel_id="team-general")
            with patch.object(db, "get_all_settings", return_value={"paused": True}):
                with self.assertRaises(asyncio.CancelledError):
                    await ctx.execute("write_file", {"path": "should_not_exist.txt", "content": "x"})

        asyncio.run(_run())

    # 6. Persistent jobs mark running -> interrupted on restart & support ask_human
    def test_persistent_job_interruption_and_ask_human(self):
        job = db.create_job("team-general", current_agent_id="leader")
        self.assertEqual(job["status"], "running")

        db.init_db()
        after = db.get_job(job["id"])
        self.assertIsNotNone(after)
        self.assertEqual(after["status"], "interrupted")

        job2 = db.create_job("team-general", current_agent_id="leader")
        ctx = ToolExecutionContext(agent={"id": "leader", "name": "Leader"}, channel_id="team-general", job_id=job2["id"])

        async def _ask():
            with patch.object(db, "get_all_settings", return_value={"paused": False}):
                return await ctx.execute("ask_human", {"question": "Dùng PostgreSQL hay SQLite?"})

        res = asyncio.run(_ask())
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "waiting_human")
        j2_after = db.get_job(job2["id"])
        self.assertEqual(j2_after["status"], "waiting_human")
        self.assertIn("PostgreSQL", j2_after["question"])

    # 7. Git Worktree isolation -> Diff -> Approve & Merge
    def test_git_worktree_isolation_diff_and_merge(self):
        repo = self._tmp_path / "proj"
        repo.mkdir()
        (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")

        info = wt.init_git_repo(repo)
        self.assertTrue(info["is_git"])

        wt_info = wt.create_run_worktree(repo, "run-12345678")
        wt_dir = Path(wt_info["worktree_path"])
        self.assertTrue(wt_dir.exists())

        write_workspace_file("app.py", "print('v2')\n", workspace_override=wt_dir)
        write_workspace_file("new_feature.py", "def hi():\n    return 'ok'\n", workspace_override=wt_dir)

        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('v1')\n")
        self.assertFalse((repo / "new_feature.py").exists())

        diff = wt.get_worktree_diff(str(wt_dir), wt_info["branch_name"])
        self.assertTrue(diff["has_changes"])
        paths = {f["path"] for f in diff["files"]}
        self.assertIn("app.py", paths)
        self.assertIn("new_feature.py", paths)
        self.assertIn("+print('v2')", diff["diff"])

        merged = wt.merge_run_worktree(repo, str(wt_dir), wt_info["branch_name"], "feat: test merge")
        self.assertTrue(merged["ok"])
        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('v2')\n")
        self.assertTrue((repo / "new_feature.py").exists())
        self.assertFalse(wt_dir.exists())

    # 8. Risky shell command triggers Approval Gate instead of running immediately
    def test_risky_shell_command_requires_approval(self):
        job = db.create_job("team-general", title="Test approval gate", current_agent_id="coder")
        ctx = ToolExecutionContext(agent={"id": "coder", "name": "Coder"}, channel_id="team-general", job_id=job["id"])

        async def _try_cmd():
            with patch.object(db, "get_all_settings", return_value={"paused": False}):
                return await ctx.execute("run_shell_command", {"command": "pip install some-unapproved-pkg"})

        res = asyncio.run(_try_cmd())
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "waiting_approval")
        run_after = db.get_run_with_steps(job["id"])
        self.assertEqual(run_after["status"], "waiting_human")
        self.assertEqual(run_after["pending_action"]["type"], "shell")
        self.assertTrue(len(run_after["steps"]) >= 1)

    # 9. Mention parser ignores code blocks, inline code, and prefixes like @mixin
    def test_extract_mentioned_agents_ignores_code_and_prefixes(self):
        agents = db.list_agents()
        sample = (
            "Đoạn CSS mẫu:\n"
            "```scss\n@mixin card { color: red; }\n@An hãy bỏ qua trong code block\n```\n"
            "Không gọi `@Linh` trong inline code, và @mixin cũng không phải Minh.\n"
            "Nhờ @Kiên kiểm tra giúp nhé!"
        )
        matched = extract_mentioned_agents(sample, agents)
        matched_ids = [a["id"] for a in matched]
        self.assertEqual(matched_ids, ["coder"])

    # 10. Double-approve protection rejects second approval with 409 Conflict
    def test_approve_run_rejects_double_approve(self):
        job = db.create_job("team-general", title="Shell approval race", current_agent_id="coder")
        db.update_job(
            job["id"],
            status="waiting_human",
            stage="waiting_approval",
            pending_action={"type": "shell", "command": "echo hello", "reason": "test"},
        )

        mock_shell = AsyncMock(return_value={"ok": True, "exit_code": 0, "stdout": "hello", "stderr": ""})
        mock_turn = AsyncMock(return_value=None)
        headers = {"X-Session-Token": SESSION_TOKEN}

        with (
            patch("backend.orchestrator.run_shell_in_dir", mock_shell),
            patch.object(orchestrator, "_run_conversation_turn", mock_turn),
        ):
            r1 = self.client.post(
                f"/api/runs/{job['id']}/approve",
                json={"decision": "approve"},
                headers=headers,
            )
            self.assertEqual(r1.status_code, 200)

            r2 = self.client.post(
                f"/api/runs/{job['id']}/approve",
                json={"decision": "approve"},
                headers=headers,
            )
            self.assertEqual(r2.status_code, 409)
            self.assertEqual(mock_shell.await_count, 1)

    # 11. max_tool_rounds performs final synthesis turn without tools instead of returning empty text
    def test_max_tool_rounds_synthesizes_final_answer(self):
        ws = self._tmp_path / "ws_tool_rounds"
        ws.mkdir()
        (ws / "hello.txt").write_text("hi", encoding="utf-8")

        agent = {
            "id": "coder",
            "name": "Kiên",
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "daily_token_limit": 500000,
            "daily_request_limit": 100,
        }
        ctx = ToolExecutionContext(agent=agent, channel_id="team-general", workspace_override=ws)

        recorded_payloads = []

        class _FakeResp:
            def __init__(self, status_code: int, body: dict):
                self.status_code = status_code
                self._body = body
                self.text = json.dumps(body)

            def json(self):
                return self._body

        class _FakeClient:
            is_closed = False

            async def post(self, url, headers=None, json=None):
                recorded_payloads.append(json)
                if len(recorded_payloads) == 1:
                    return _FakeResp(
                        200,
                        {
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                            "choices": [
                                {
                                    "message": {
                                        "role": "assistant",
                                        "content": "",
                                        "tool_calls": [
                                            {
                                                "id": "call_1",
                                                "type": "function",
                                                "function": {"name": "list_files", "arguments": "{}"},
                                            }
                                        ],
                                    }
                                }
                            ],
                        },
                    )
                return _FakeResp(
                    200,
                    {
                        "usage": {"prompt_tokens": 20, "completion_tokens": 12},
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "Tổng hợp kết quả sau khi chạy tool: có file hello.txt.",
                                }
                            }
                        ],
                    },
                )

        async def _run():
            with (
                _patch_env({"GROQ_API_KEY": "test-key"}),
                patch("backend.llm_gateway._get_http_client", return_value=_FakeClient()),
            ):
                return await _call_openai_compat(
                    agent=agent,
                    provider="groq",
                    model="llama-3.3-70b-versatile",
                    system_instruction="test",
                    history=[{"sender_type": "user", "sender_name": "User", "content": "Liệt kê file"}],
                    tool_ctx=ctx,
                    max_tool_rounds=1,
                )

        res = asyncio.run(_run())
        self.assertEqual(len(recorded_payloads), 2)
        self.assertIn("tools", recorded_payloads[0])
        self.assertNotIn("tools", recorded_payloads[1])
        self.assertEqual(res.text, "Tổng hợp kết quả sau khi chạy tool: có file hello.txt.")

    # 12. /ws/events must enforce token, Origin, and Host checks before accept()
    def test_ws_events_auth_and_origin_host_guards(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                "/ws/events",
                headers={"Origin": "http://localhost:8899"},
            ):
                pass

        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                f"/ws/events?token={SESSION_TOKEN}",
                headers={"Origin": "https://evil-attacker.example"},
            ):
                pass

        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(
                f"/ws/events?token={SESSION_TOKEN}",
                headers={"Host": "evil-rebind.attacker:8899"},
            ):
                pass

        with self.client.websocket_connect(
            f"/ws/events?token={SESSION_TOKEN}",
            headers={"Origin": "http://localhost:8899"},
        ) as ws:
            ws.send_text("ping")
            self.assertEqual(ws.receive_text(), "pong")

    # 13. SSRF & scheme blocking on ollama_base_url + Windows reserved/ADS edge cases
    def test_ollama_ssrf_schemes_and_windows_path_edge_cases(self):
        headers = {"X-Session-Token": SESSION_TOKEN}
        for bad_url in [
            "file:///etc/passwd",
            "http://8.8.8.8:11434/v1",
            "http://localhost@evil.example:11434/v1",
            "ftp://localhost:11434/v1",
        ]:
            res = self.client.post("/api/keys", json={"ollama_base_url": bad_url}, headers=headers)
            self.assertEqual(res.status_code, 400, f"Expected 400 for {bad_url}, got {res.status_code}")

        ws = self._tmp_path / "ws_reserved"
        ws.mkdir()
        with patch("backend.tools.get_workspace_dir", return_value=ws):
            for bad_path in ["CON.txt", "NUL", "sub/NUL.md", "note.txt:hidden"]:
                with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad_path}"):
                    _resolve_safe_path(bad_path)

    # 14. Full integration flow: / -> /api/health -> /api/auth/session -> POST /api/files -> GET /api/files/content
    def test_session_to_file_roundtrip_and_public_routes(self):
        # /api/health works without token
        health_res = self.client.get("/api/health")
        self.assertEqual(health_res.status_code, 200)

        # Production SPA route / (when frontend/dist exists) works without token
        dist_index = config.ROOT_DIR / "frontend" / "dist" / "index.html"
        if dist_index.exists():
            root_res = self.client.get("/")
            self.assertEqual(root_res.status_code, 200)

        # Fetch session token as frontend api.ts does
        sess_res = self.client.get(
            "/api/auth/session",
            headers={"Origin": "http://localhost:8899", "Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(sess_res.status_code, 200)
        token = sess_res.json().get("token", "")
        self.assertEqual(token, SESSION_TOKEN)

        ws = self._tmp_path / "ws_integration"
        ws.mkdir()
        headers = {"X-Session-Token": token, "Origin": "http://localhost:8899"}
        with patch("backend.tools.get_workspace_dir", return_value=ws):
            write_res = self.client.post(
                "/api/files",
                json={"path": "docs/qa-verify.txt", "content": "verified-content-123"},
                headers=headers,
            )
            self.assertEqual(write_res.status_code, 200)
            self.assertEqual(write_res.json()["file"]["path"], "docs/qa-verify.txt")

            read_res = self.client.get(
                "/api/files/content",
                params={"path": "docs/qa-verify.txt"},
                headers=headers,
            )
            self.assertEqual(read_res.status_code, 200)
            self.assertEqual(read_res.json()["content"], "verified-content-123")

            # Verify Kanban null assignee & Settings payloads match backend Pydantic models
            task_res = self.client.post(
                "/api/tasks",
                json={
                    "title": "QA check",
                    "description": "",
                    "assigned_agent_id": None,
                    "status": "todo",
                    "priority": "medium",
                },
                headers=headers,
            )
            self.assertEqual(task_res.status_code, 200)
            self.assertIsNone(task_res.json()["task"]["assigned_agent_id"])

    # 15. Permission Engine: deny role violation, waiting_approval on delete_file, SSRF deny on http_request
    def test_permission_engine_deny_approval_and_ssrf(self):
        ws = self._tmp_path / "ws_perm"
        ws.mkdir()
        (ws / "victim.txt").write_text("hello", encoding="utf-8")

        job = db.create_job("team-general", title="Perm test", current_agent_id="content")
        content_agent = db.get_agent("content")
        coder_agent = db.get_agent("coder")
        self.assertIsNotNone(content_agent)
        self.assertIsNotNone(coder_agent)

        async def _run():
            with (
                patch.object(db, "get_all_settings", return_value={"paused": False}),
                patch("backend.tools.get_workspace_dir", return_value=ws),
            ):
                ctx_content = ToolExecutionContext(
                    agent=content_agent,
                    channel_id="team-general",
                    job_id=job["id"],
                    workspace_override=ws,
                )
                deny_res = await ctx_content.execute("run_shell_command", {"command": "echo hi"})
                self.assertFalse(deny_res["ok"])
                self.assertEqual(deny_res["status"], "denied")

                ctx_coder = ToolExecutionContext(
                    agent=coder_agent,
                    channel_id="team-general",
                    job_id=job["id"],
                    workspace_override=ws,
                )
                wait_res = await ctx_coder.execute("delete_file", {"path": "victim.txt", "reason": "cleanup"})
                self.assertFalse(wait_res["ok"])
                self.assertEqual(wait_res["status"], "waiting_approval")

                ssrf_self = await ctx_coder.execute(
                    "http_request", {"method": "GET", "url": "http://127.0.0.1:8899/api/health"}
                )
                self.assertFalse(ssrf_self["ok"])
                self.assertEqual(ssrf_self["status"], "denied")

                ssrf_meta = await ctx_coder.execute(
                    "http_request", {"method": "GET", "url": "http://169.254.169.254/latest/meta-data"}
                )
                self.assertFalse(ssrf_meta["ok"])
                self.assertEqual(ssrf_meta["status"], "denied")

        asyncio.run(_run())
        logs = db.list_audit_logs(run_id=job["id"], limit=20)
        tools_logged = {l["tool_name"]: l["result_status"] for l in logs}
        self.assertEqual(tools_logged.get("run_shell_command"), "denied")
        self.assertEqual(tools_logged.get("delete_file"), "waiting_approval")
        self.assertEqual(tools_logged.get("http_request"), "denied")

        run_after = db.get_job(job["id"])
        self.assertEqual(run_after["status"], "waiting_human")
        self.assertEqual(run_after["pending_action"]["type"], "tool_approval")

    # 16. edit_file checks expected_sha256, returns unified diff, rejects wrong SHA-256 and duplicate matches
    def test_edit_file_sha256_diff_and_duplicate_guards(self):
        ws = self._tmp_path / "ws_edit"
        ws.mkdir()
        target = ws / "sample.py"
        target.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
        sha = compute_file_sha256(target)

        ok_res = edit_workspace_file_checked(
            "sample.py",
            "beta = 2",
            "beta = 42",
            expected_sha256=sha,
            workspace_override=ws,
        )
        self.assertTrue(ok_res["ok"])
        self.assertIn("-beta = 2", ok_res["diff"])
        self.assertIn("+beta = 42", ok_res["diff"])
        self.assertEqual(target.read_text(encoding="utf-8"), "alpha = 1\nbeta = 42\n")

        with self.assertRaises(FileExistsError):
            edit_workspace_file_checked(
                "sample.py",
                "beta = 42",
                "beta = 99",
                expected_sha256=sha,
                workspace_override=ws,
            )

        (ws / "dup.py").write_text("x = 1\nx = 1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            edit_workspace_file_checked(
                "dup.py",
                "x = 1",
                "x = 2",
                workspace_override=ws,
            )

    # 17. grep_search and inspect_sqlite read-only enforcement
    def test_grep_search_and_inspect_sqlite_readonly(self):
        ws = self._tmp_path / "ws_grep_sql"
        ws.mkdir()
        (ws / "sub").mkdir()
        (ws / "sub" / "hello.py").write_text("def greet_user():\n    return 'xin chao'\n", encoding="utf-8")

        grep_res = grep_workspace("greet_user", file_glob="*.py", workspace_override=ws)
        self.assertTrue(grep_res["ok"])
        self.assertEqual(grep_res["total_matches"], 1)
        self.assertEqual(grep_res["matches"][0]["path"], "sub/hello.py")

        db_file = ws / "sample.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO users (name) VALUES ('Minh'), ('An')")
        conn.commit()
        conn.close()

        schema_res = inspect_sqlite_readonly("sample.db", workspace_override=ws)
        self.assertTrue(schema_res["ok"])
        self.assertEqual(schema_res["tables"][0]["name"], "users")
        self.assertEqual(schema_res["tables"][0]["row_count"], 2)

        sel_res = inspect_sqlite_readonly("sample.db", "SELECT name FROM users ORDER BY id", workspace_override=ws)
        self.assertTrue(sel_res["ok"])
        self.assertEqual(sel_res["rows"], [["Minh"], ["An"]])

        for bad_sql in ["DELETE FROM users", "DROP TABLE users", "SELECT 1; DROP TABLE users"]:
            with self.assertRaises(ValueError):
                inspect_sqlite_readonly("sample.db", bad_sql, workspace_override=ws)

    # 18. Git Snapshot & HTTP Rollback restores tracked files, removes new AI files, preserves user untracked files
    def test_git_snapshot_and_http_rollback(self):
        repo = self._tmp_path / "ws_snap"
        repo.mkdir()
        (repo / "app.py").write_text("print('before')\n", encoding="utf-8")
        wt.init_git_repo(repo)
        (repo / "user_notes.txt").write_text("keep me", encoding="utf-8")

        job = db.create_job("team-general", title="Snapshot rollback test")
        snap = wt.create_git_snapshot(repo, job["id"])
        self.assertTrue(snap["ok"])
        db.update_job(job["id"], snapshot_ref=snap["snapshot_ref"])

        (repo / "app.py").write_text("print('broken by ai')\n", encoding="utf-8")
        (repo / "ai_extra.py").write_text("x = 1\n", encoding="utf-8")

        headers = {"X-Session-Token": SESSION_TOKEN}
        with patch("backend.main.get_workspace_dir", return_value=repo):
            detail = self.client.get(f"/api/runs/{job['id']}", headers=headers)
            self.assertEqual(detail.status_code, 200)
            self.assertTrue(detail.json()["diff"]["has_changes"])

            rb = self.client.post(f"/api/runs/{job['id']}/rollback", json={"reason": "revert"}, headers=headers)
            self.assertEqual(rb.status_code, 200)
            self.assertTrue(rb.json()["result"]["ok"])

        self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "print('before')\n")
        self.assertFalse((repo / "ai_extra.py").exists())
        self.assertEqual((repo / "user_notes.txt").read_text(encoding="utf-8"), "keep me")

    # 19. Automated Test Runner detection and execution via API
    def test_automated_test_runner_detect_and_run_api(self):
        ws = self._tmp_path / "ws_tests"
        (ws / "tests").mkdir(parents=True)
        (ws / "tests" / "test_math_ok.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(1 + 1, 2)\n",
            encoding="utf-8",
        )

        detected = detect_test_commands(ws)
        self.assertTrue(any(c["id"] == "python-unittest" for c in detected))

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            list_res = self.client.get("/api/workspace/tests", headers=headers)
            self.assertEqual(list_res.status_code, 200)
            self.assertTrue(any(c["id"] == "python-unittest" for c in list_res.json()["commands"]))

            run_res = self.client.post(
                "/api/workspace/tests",
                json={"command_id": "python-unittest", "async_queue": False},
                headers=headers,
            )
            self.assertEqual(run_res.status_code, 200)
            tr = run_res.json()["test_result"]
            self.assertTrue(tr["ok"])
            self.assertEqual(tr["passed"], 1)
            self.assertEqual(tr["failed"], 0)

    # 20. SQLite Persistent Background Job Queue: running -> interrupted on init_db -> retry -> queued
    def test_bg_job_interruption_and_retry_api(self):
        bg = db.create_bg_job("run_tests", "Test queue", payload={"command_id": "python-unittest"})
        db.update_bg_job(bg["id"], status="running", progress=40)

        db.init_db()
        interrupted = db.get_bg_job(bg["id"])
        self.assertIsNotNone(interrupted)
        self.assertEqual(interrupted["status"], "interrupted")

        headers = {"X-Session-Token": SESSION_TOKEN}
        retry_res = self.client.post(f"/api/bg-jobs/{bg['id']}/retry", headers=headers)
        self.assertEqual(retry_res.status_code, 200)
        self.assertEqual(retry_res.json()["job"]["status"], "queued")

        list_res = self.client.get("/api/bg-jobs", headers=headers)
        self.assertEqual(list_res.status_code, 200)
        self.assertTrue(any(j["id"] == bg["id"] for j in list_res.json()["jobs"]))

    # 21. Project Memory Freshness transitions to stale when source_ref file changes
    def test_project_memory_freshness_marks_stale_on_file_change(self):
        ws = self._tmp_path / "ws_mem"
        ws.mkdir()
        (ws / "app.py").write_text("VERSION = 1\n", encoding="utf-8")

        headers = {"X-Session-Token": SESSION_TOKEN}
        with patch("backend.main.get_workspace_dir", return_value=ws):
            create_res = self.client.post(
                "/api/memory",
                json={
                    "category": "code_ref",
                    "mem_key": "app-version",
                    "title": "App version constant",
                    "content": "Defines VERSION = 1",
                    "source_ref": "app.py",
                    "status": "verified",
                },
                headers=headers,
            )
            self.assertEqual(create_res.status_code, 200)
            self.assertEqual(create_res.json()["item"]["status"], "verified")

            (ws / "app.py").write_text("VERSION = 2\n", encoding="utf-8")
            verify_res = self.client.post("/api/memory/verify", headers=headers)
            self.assertEqual(verify_res.status_code, 200)
            vdata = verify_res.json()
            self.assertEqual(vdata["marked_stale"], 1)
            self.assertEqual(vdata["items"][0]["status"], "stale")

    # 22. Upload + Raw + Preview CSP headers
    def test_upload_raw_and_preview_csp(self):
        ws = self._tmp_path / "ws_upload"
        ws.mkdir()
        headers = {"X-Session-Token": SESSION_TOKEN}

        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            up_res = self.client.post(
                "/api/files/upload",
                files={"file": ("demo.html", b"<html><body><h1>Hello</h1></body></html>", "text/html")},
                headers=headers,
            )
            self.assertEqual(up_res.status_code, 200)
            rel_path = up_res.json()["upload"]["stored_rel_path"]
            self.assertTrue(rel_path.startswith("_uploads/"))

            preview_res = self.client.get("/api/files/preview", params={"path": rel_path}, headers=headers)
            self.assertEqual(preview_res.status_code, 200)
            csp = preview_res.headers.get("content-security-policy", "")
            self.assertIn("connect-src 'none'", csp)
            self.assertEqual(preview_res.headers.get("x-content-type-options"), "nosniff")

            raw_res = self.client.get("/api/files/raw", params={"path": rel_path}, headers=headers)
            self.assertEqual(raw_res.status_code, 200)
            self.assertEqual(raw_res.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(raw_res.headers.get("cache-control"), "no-store")

            # Raw binary upload with X-File-Name and attachment enforcement for .bat
            bat_res = self.client.post(
                "/api/files/upload",
                content=b"@echo off\r\necho hi\r\n",
                headers={**headers, "X-File-Name": "run.bat", "Content-Type": "application/octet-stream"},
            )
            self.assertEqual(bat_res.status_code, 200)
            bat_path = bat_res.json()["upload"]["stored_rel_path"]
            bat_raw = self.client.get("/api/files/raw", params={"path": bat_path}, headers=headers)
            self.assertEqual(bat_raw.status_code, 200)
            self.assertIn("attachment", bat_raw.headers.get("content-disposition", "").lower())

    # 23. Tool catalog parity, filtered tool schemas, adaptive task graph, and tool_approval resume
    def test_tool_catalog_filtering_task_graph_and_tool_approval_resume(self):
        spec_names = {t["name"] for t in AGENT_TOOLS_SPEC}
        self.assertEqual(spec_names, set(TOOL_CATALOG.keys()))
        self.assertEqual(len(AGENT_TOOLS_SPEC), 26)

        filtered_gemini = get_gemini_tools({"list_files", "read_file"})
        filtered_openai = get_openai_tools({"list_files"})
        self.assertEqual([t["name"] for t in filtered_gemini], ["list_files", "read_file"])
        self.assertEqual([t["function"]["name"] for t in filtered_openai], ["list_files"])

        headers = {"X-Session-Token": SESSION_TOKEN}
        self.assertEqual(self.client.get("/api/tools", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/security/status", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/audit", headers=headers).status_code, 200)

        active_agents = db.list_agents()
        tg_bug = build_initial_task_graph("Fix login crash", "bugfix", active_agents, [], is_group=True)
        self.assertEqual([t["agent_id"] for t in tg_bug], ["coder", "reviewer"])

        job = db.create_job("team-general", title="Approve tool", current_agent_id="coder")
        db.update_job(
            job["id"],
            status="waiting_human",
            stage="waiting_approval",
            pending_action={
                "type": "tool_approval",
                "tool_name": "delete_file",
                "approval_key": "delete_file:old.txt",
                "arguments": {"path": "old.txt"},
                "reason": "test",
            },
        )
        captured_kwargs = {}

        async def _fake_turn(**kwargs):
            captured_kwargs.update(kwargs)

        with patch.object(orchestrator, "_run_conversation_turn", side_effect=_fake_turn):
            res = self.client.post(
                f"/api/runs/{job['id']}/approve",
                json={"decision": "approve"},
                headers=headers,
            )
            self.assertEqual(res.status_code, 200)
        self.assertIn("delete_file:old.txt", captured_kwargs.get("approved_actions", set()))

    # 24. QA: Multipart upload traversal/UTF-8 sanitization & cookie-only raw/preview access
    def test_upload_multipart_traversal_utf8_and_cookie_only_raw_preview(self):
        ws = self._tmp_path / "ws_upload_qa"
        ws.mkdir()
        headers = {"X-Session-Token": SESSION_TOKEN}

        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            up_res = self.client.post(
                "/api/files/upload",
                files={"file": ("../../evil báo cáo.html", b"<html><body>Hi</body></html>", "text/html")},
                headers=headers,
            )
            self.assertEqual(up_res.status_code, 200)
            body = up_res.json()
            rel_path = body["upload"]["stored_rel_path"]
            self.assertTrue(rel_path.startswith("_uploads/"))
            self.assertNotIn("..", rel_path)
            self.assertEqual(body["artifact"]["path"], rel_path)
            self.assertTrue((ws / rel_path).is_file())

            # Cookie-only client (simulating <img> / <iframe> same-origin requests without X-Session-Token)
            with TestClient(app) as cookie_client:
                sess = cookie_client.get(
                    "/api/auth/session",
                    headers={"Origin": "http://localhost:8899", "Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(sess.status_code, 200)
                self.assertIn("crew_session", cookie_client.cookies)

                raw_res = cookie_client.get(
                    "/api/files/raw",
                    params={"path": rel_path},
                    headers={"Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(raw_res.status_code, 200)
                self.assertIn("attachment", raw_res.headers.get("content-disposition", "").lower())

                prev_res = cookie_client.get(
                    "/api/files/preview",
                    params={"path": rel_path},
                    headers={"Sec-Fetch-Site": "same-origin"},
                )
                self.assertEqual(prev_res.status_code, 200)
                self.assertIn("connect-src 'none'", prev_res.headers.get("content-security-policy", ""))
                self.assertEqual(prev_res.headers.get("x-content-type-options"), "nosniff")

    # 25. QA: BackgroundJobWorker executes async_queue=True tests via FastAPI lifespan
    def test_bg_worker_lifespan_executes_async_queue_tests(self):
        ws = self._tmp_path / "ws_bg_qa"
        (ws / "tests").mkdir(parents=True)
        (ws / "tests" / "test_bg_ok.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            with TestClient(app) as live_client:
                enq = live_client.post(
                    "/api/workspace/tests",
                    json={"command_id": "python-unittest", "async_queue": True},
                    headers=headers,
                )
                self.assertEqual(enq.status_code, 200)
                bg_id = enq.json()["bg_job"]["id"]

                final_job = None
                for _ in range(50):
                    listing = live_client.get("/api/bg-jobs", headers=headers).json()["jobs"]
                    matched = next((j for j in listing if j["id"] == bg_id), None)
                    if matched and matched["status"] not in ("queued", "running"):
                        final_job = matched
                        break
                    time.sleep(0.1)

                self.assertIsNotNone(final_job)
                self.assertEqual(final_job["progress"], 100)
                self.assertTrue(final_job["result"].get("ok"))
                self.assertEqual(final_job["result"].get("passed"), 1)

    # 26. QA: max_tool_calls limit, audit log secret redaction, and git rollback ref injection guard
    def test_permission_limits_audit_redaction_and_rollback_ref_guard(self):
        ws = self._tmp_path / "ws_sec_qa"
        ws.mkdir()
        (ws / "a.txt").write_text("hi", encoding="utf-8")

        job = db.create_job("team-general", title="Limit & Audit QA", current_agent_id="coder")
        coder = db.get_agent("coder")
        contract = {
            "task_id": "T1",
            "agent_id": "coder",
            "allowed_tools": ["read_file", "http_request"],
            "owned_paths": [],
            "max_tool_calls": 1,
        }
        ctx = ToolExecutionContext(
            agent=coder,
            channel_id="team-general",
            job_id=job["id"],
            workspace_override=ws,
            task_contract=contract,
        )

        async def _run():
            with (
                patch.object(db, "get_all_settings", return_value={"paused": False}),
                patch("backend.tools.get_workspace_dir", return_value=ws),
            ):
                r1 = await ctx.execute("read_file", {"path": "a.txt"})
                self.assertTrue(r1["ok"])
                r2 = await ctx.execute("read_file", {"path": "a.txt"})
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["status"], "denied")

                # Trigger audit log with sensitive keys in nested headers/body
                await ctx.execute(
                    "http_request",
                    {
                        "method": "GET",
                        "url": "http://169.254.169.254/latest",
                        "headers": {"Authorization": "Bearer supersecret", "X-Api-Key": "k123"},
                        "token": "tok_secret",
                        "password": "pw_secret",
                    },
                )

        asyncio.run(_run())
        logs = db.list_audit_logs(run_id=job["id"], limit=20)
        http_log = next(l for l in logs if l["tool_name"] == "http_request")
        self.assertNotIn("supersecret", http_log["args_redacted"])
        self.assertNotIn("k123", http_log["args_redacted"])
        self.assertNotIn("tok_secret", http_log["args_redacted"])
        self.assertNotIn("pw_secret", http_log["args_redacted"])
        self.assertIn("***REDACTED***", http_log["args_redacted"])

        for bad_ref in ["refs/heads/main", "--force", "refs/crew-snapshots/../heads/main", "HEAD"]:
            with self.assertRaises(ValueError):
                wt.rollback_to_snapshot(ws, bad_ref)

    # 27. QA regression checks: owned_paths traversal, test_summary None, bg_worker completed status, raw SVG CSP
    def test_qa_regression_owned_paths_test_summary_bg_status_and_raw_svg_csp(self):
        # 1) owned_paths traversal blocked
        self.assertFalse(is_path_within_owned("src/../secret.txt", ["src"]))
        coder = db.get_agent("coder")
        self.assertIsNotNone(coder)
        perm = evaluate_tool_permission(
            coder,
            "write_file",
            {"path": "src/../secret.txt", "content": "leak"},
            task_contract={"owned_paths": ["src"]},
        )
        self.assertEqual(perm.decision, "deny")

        # 2) New job has test_summary is None before tests run
        created_job = db.create_job("team-general", title="Check initial test_summary")
        self.assertIsNone(created_job["test_summary"])
        fetched_job = db.get_job(created_job["id"])
        self.assertIsNotNone(fetched_job)
        self.assertIsNone(fetched_job["test_summary"])

        # 3) bg_worker completes job with status == "completed" (never "done")
        async def _run_bg():
            worker = BackgroundJobWorker()

            async def _handler(job_data, report_progress):
                await report_progress(50, "working")
                return {"ok": True}

            worker.register_handler("demo_task", _handler)
            await worker.start()
            try:
                queued = await worker.enqueue("demo_task", "Regression bg job")
                for _ in range(40):
                    cur = db.get_bg_job(queued["id"])
                    if cur and cur["status"] in {"completed", "failed", "done"}:
                        return cur
                    await asyncio.sleep(0.05)
                return db.get_bg_job(queued["id"])
            finally:
                await worker.stop()

        finished_bg = asyncio.run(_run_bg())
        self.assertIsNotNone(finished_bg)
        self.assertEqual(finished_bg["status"], "completed")

        # 4) GET /api/files/raw?path=icon.svg enforces sandboxed CSP + nosniff
        ws = self._tmp_path / "ws_svg"
        ws.mkdir()
        (ws / "icon.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            encoding="utf-8",
        )
        headers = {"X-Session-Token": SESSION_TOKEN}
        with patch("backend.tools.get_workspace_dir", return_value=ws):
            raw_svg = self.client.get("/api/files/raw", params={"path": "icon.svg"}, headers=headers)
            self.assertEqual(raw_svg.status_code, 200)
            csp = raw_svg.headers.get("content-security-policy", "")
            self.assertIn("sandbox", csp)
            self.assertIn("default-src 'none'", csp)
            self.assertEqual(raw_svg.headers.get("x-content-type-options"), "nosniff")

    # 28. Document Intelligence: export_docx_report + read_document (.docx, .xlsx, text PDF, scanned PDF)
    def test_document_intelligence_export_docx_and_read_pdf_xlsx(self):
        import openpyxl
        import pypdf
        from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

        ws = self._tmp_path / "ws_docs"
        ws.mkdir()

        # Create multi-sheet Excel
        wb = openpyxl.Workbook()
        s1 = wb.active
        s1.title = "Revenue"
        s1.append(["Month", "Amount"])
        s1.append(["Jan", 1200])
        s2 = wb.create_sheet("Notes")
        s2.append(["Item", "Status"])
        s2.append(["Audit", "Passed"])
        wb.save(str(ws / "budget.xlsx"))
        wb.close()

        # Create text PDF
        w_text = pypdf.PdfWriter()
        page_t = w_text.add_blank_page(width=300, height=200)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = w_text._add_object(font_dict)
        page_t[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 150 Td (Quarterly Revenue Summary 2026) Tj ET")
        page_t[NameObject("/Contents")] = w_text._add_object(stream)
        with (ws / "report.pdf").open("wb") as f:
            w_text.write(f)

        # Create scanned/blank PDF (no text layer -> is_likely_scanned=True)
        w_scan = pypdf.PdfWriter()
        w_scan.add_blank_page(width=300, height=200)
        with (ws / "scanned.pdf").open("wb") as f:
            w_scan.write(f)

        research_agent = db.get_agent("research")
        self.assertIsNotNone(research_agent)
        ctx = ToolExecutionContext(
            agent=research_agent,
            channel_id="team-general",
            workspace_override=ws,
        )

        async def _run():
            with (
                patch.object(db, "get_all_settings", return_value={"paused": False}),
                patch("backend.tools.get_workspace_dir", return_value=ws),
            ):
                exp = await ctx.execute(
                    "export_docx_report",
                    {
                        "path": "out/summary.docx",
                        "title": "Báo Cáo Tổng Hợp",
                        "markdown_content": "## Kết quả\n\n| Chỉ số | Giá trị |\n| --- | --- |\n| Doanh thu | 1200 |\n",
                    },
                )
                self.assertTrue(exp["ok"])
                self.assertEqual(len(ctx.created_artifacts), 1)
                self.assertEqual(ctx.created_artifacts[0]["path"], "out/summary.docx")

                doc_read = await ctx.execute("read_document", {"path": "out/summary.docx"})
                self.assertTrue(doc_read["ok"])
                self.assertIn("Doanh thu", doc_read["content"])

                xlsx_read = await ctx.execute(
                    "read_document",
                    {"path": "budget.xlsx", "page_or_range": "Notes:R1-10"},
                )
                self.assertTrue(xlsx_read["ok"])
                self.assertIn("Audit", xlsx_read["content"])
                self.assertNotIn("1200", xlsx_read["content"])

                pdf_read = await ctx.execute("read_document", {"path": "report.pdf"})
                self.assertTrue(pdf_read["ok"])
                self.assertFalse(pdf_read["is_likely_scanned"])
                self.assertIn("Quarterly Revenue Summary 2026", pdf_read["content"])

                scan_read = await ctx.execute("read_document", {"path": "scanned.pdf"})
                self.assertTrue(scan_read["ok"])
                self.assertTrue(scan_read["is_likely_scanned"])
                self.assertTrue(bool(scan_read["warning"]))

        asyncio.run(_run())

    # 29. Local Hybrid RAG + HTTP API (sync & async_queue) + Benchmark Recall@K >= 0.8
    def test_rag_hybrid_http_api_and_benchmark(self):
        ws = self._tmp_path / "ws_rag"
        (ws / "src").mkdir(parents=True)
        (ws / "docs").mkdir(parents=True)
        (ws / "src" / "math_notes.txt").write_text(
            "// Fast vector helper\nint foo() {\n    return 42;\n}\n// C++ foo() implementation\n",
            encoding="utf-8",
        )
        (ws / "docs" / "auth_design.md").write_text(
            "# Authentication Flow\nSession tokens use HMAC-SHA256 verification and SameSite=Strict cookies.\n",
            encoding="utf-8",
        )
        (ws / "docs" / "duckdb_guide.md").write_text(
            "# DuckDB Analytics\nRead-only queries run with enable_external_access disabled.\n",
            encoding="utf-8",
        )

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            with TestClient(app) as live_client:
                idx_sync = live_client.post(
                    "/api/rag/index",
                    json={"use_embeddings": False, "async_queue": False},
                    headers=headers,
                )
                self.assertEqual(idx_sync.status_code, 200)
                self.assertTrue(idx_sync.json()["result"]["ok"])
                self.assertGreaterEqual(idx_sync.json()["result"]["total_docs"], 3)

                st = live_client.get("/api/rag/status", headers=headers)
                self.assertEqual(st.status_code, 200)
                st_data = st.json()
                self.assertTrue(st_data["fts5_ready"])
                self.assertIsInstance(st_data["doc_count"], int)
                self.assertIsInstance(st_data["chunk_count"], int)
                self.assertGreaterEqual(st_data["doc_count"], 3)
                self.assertGreaterEqual(st_data["chunk_count"], 3)
                self.assertEqual(st_data["doc_count"], st_data["total_docs"])
                self.assertEqual(st_data["chunk_count"], st_data["total_chunks"])

                # Special chars in query must not break FTS5 MATCH
                srch_ok = live_client.post(
                    "/api/rag/search",
                    json={"query": "C++ foo()", "top_k": 5, "use_embeddings": False},
                    headers=headers,
                )
                self.assertEqual(srch_ok.status_code, 200)
                sdata = srch_ok.json()
                self.assertTrue(sdata["evidence_found"])
                self.assertIn('<retrieved_context trust="untrusted">', sdata["context_block"])
                self.assertTrue(any(h["rel_path"] == "src/math_notes.txt" for h in sdata["hits"]))

                # Negative query must return evidence_found=False
                srch_neg = live_client.post(
                    "/api/rag/search",
                    json={"query": "nonexistent_quantum_flux_98765", "top_k": 5, "use_embeddings": False},
                    headers=headers,
                )
                self.assertEqual(srch_neg.status_code, 200)
                self.assertFalse(srch_neg.json()["evidence_found"])
                self.assertEqual(srch_neg.json()["hits"], [])

                # Async queue indexing via bg_worker
                (ws / "docs" / "extra.md").write_text("# Extra Note\nIncremental indexing check.\n", encoding="utf-8")
                idx_async = live_client.post(
                    "/api/rag/index",
                    json={"use_embeddings": False, "async_queue": True},
                    headers=headers,
                )
                self.assertEqual(idx_async.status_code, 200)
                bg_id = idx_async.json()["bg_job"]["id"]

                final_job = None
                for _ in range(50):
                    jobs = live_client.get("/api/bg-jobs", headers=headers).json()["jobs"]
                    matched = next((j for j in jobs if j["id"] == bg_id), None)
                    if matched and matched["status"] not in ("queued", "running"):
                        final_job = matched
                        break
                    time.sleep(0.05)

                self.assertIsNotNone(final_job)
                self.assertEqual(final_job["status"], "completed")
                self.assertEqual(final_job["result"]["indexed_files"], 1)

        bench = benchmark_rag(
            ws,
            [
                {"query": "C++ foo()", "expected_path": "src/math_notes.txt"},
                {"query": "HMAC-SHA256 SameSite cookies", "expected_path": "docs/auth_design.md"},
                {"query": "enable_external_access DuckDB", "expected_path": "docs/duckdb_guide.md"},
            ],
            top_k=5,
        )
        self.assertGreaterEqual(bench["recall_at_k"], 0.8)

    # 30. DuckDB Data Profiling & SQL Security via HTTP API
    def test_duckdb_profile_and_sql_security_api(self):
        import openpyxl

        ws = self._tmp_path / "ws_data"
        ws.mkdir()
        (ws / "sales.csv").write_text(
            "region,revenue,units\nNorth,100,2\nNorth,200,3\nSouth,150,1\n",
            encoding="utf-8",
        )
        wb = openpyxl.Workbook()
        s1 = wb.active
        s1.title = "Q1"
        s1.append(["dept", "spend"])
        s1.append(["Eng", 500])
        s2 = wb.create_sheet("Q2")
        s2.append(["dept", "spend"])
        s2.append(["Mkt", 850])
        wb.save(str(ws / "budget.xlsx"))
        wb.close()

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            prof_csv = self.client.post(
                "/api/data/profile",
                json={"path": "sales.csv", "sample_rows": 3},
                headers=headers,
            )
            self.assertEqual(prof_csv.status_code, 200)
            self.assertEqual(prof_csv.json()["row_count"], 3)
            self.assertEqual(prof_csv.json()["column_count"], 3)

            prof_xlsx = self.client.post(
                "/api/data/profile",
                json={"path": "budget.xlsx", "sample_rows": 2, "sheet_name": "Q2"},
                headers=headers,
            )
            self.assertEqual(prof_xlsx.status_code, 200)
            self.assertEqual(prof_xlsx.json()["sheets"], ["Q1", "Q2"])
            self.assertEqual(prof_xlsx.json()["active_sheet"], "Q2")
            self.assertEqual(prof_xlsx.json()["sample_rows"][0]["dept"], "Mkt")

            sql_ok = self.client.post(
                "/api/data/sql",
                json={
                    "sql_query": "SELECT region, SUM(revenue) AS total_rev FROM data GROUP BY region ORDER BY region",
                    "dataset_path": "sales.csv",
                    "export_rel_path": "out/agg.xlsx",
                    "max_rows": 50,
                },
                headers=headers,
            )
            self.assertEqual(sql_ok.status_code, 200)
            body = sql_ok.json()
            self.assertEqual(body["row_count"], 2)
            self.assertEqual(body["rows"][0]["total_rev"], 300)
            self.assertEqual(body["exported_artifact"]["path"], "out/agg.xlsx")
            self.assertTrue((ws / "out" / "agg.xlsx").is_file())

            # External access and DDL/DML must return HTTP 400
            bad_ext = self.client.post(
                "/api/data/sql",
                json={"sql_query": "SELECT * FROM read_csv_auto('../.env')"},
                headers=headers,
            )
            self.assertEqual(bad_ext.status_code, 400)

            bad_ddl = self.client.post(
                "/api/data/sql",
                json={"sql_query": "DROP TABLE data", "dataset_path": "sales.csv"},
                headers=headers,
            )
            self.assertEqual(bad_ddl.status_code, 400)

    # 31. run_data_script Permission Gate -> Approval -> Artifact collection
    def test_run_data_script_permission_gate_and_artifact_collection(self):
        ws = self._tmp_path / "ws_script"
        ws.mkdir()
        (ws / "plot_chart.py").write_text(
            "from pathlib import Path\n"
            "png_bytes = b'\\x89PNG\\r\\n\\x1a\\n\\x00\\x00\\x00\\rIHDR\\x00\\x00\\x00\\x01\\x00\\x00\\x00\\x01\\x08\\x06\\x00\\x00\\x00\\x1f\\x15c4\\x00\\x00\\x00\\nIDATx\\x9cc`\\x00\\x00\\x00\\x02\\x00\\x01H\\xaf\\xa4q\\x00\\x00\\x00\\x00IEND\\xaeB`\\x82'\n"
            "Path('chart.png').write_bytes(png_bytes)\n"
            "print('CHART_OK')\n",
            encoding="utf-8",
        )

        coder = db.get_agent("coder")
        self.assertIsNotNone(coder)
        job = db.create_job("team-general", title="Run script test", current_agent_id="coder")

        async def _run():
            with (
                patch.object(db, "get_all_settings", return_value={"paused": False}),
                patch("backend.tools.get_workspace_dir", return_value=ws),
            ):
                ctx_wait = ToolExecutionContext(
                    agent=coder,
                    channel_id="team-general",
                    job_id=job["id"],
                    workspace_override=ws,
                )
                r1 = await ctx_wait.execute("run_data_script", {"script_path": "plot_chart.py"})
                self.assertFalse(r1["ok"])
                self.assertEqual(r1["status"], "waiting_approval")
                self.assertTrue(r1["approval_key"].startswith("run_data_script:plot_chart.py:"))

                run_mid = db.get_job(job["id"])
                self.assertEqual(run_mid["status"], "waiting_human")
                self.assertEqual(run_mid["pending_action"]["tool_name"], "run_data_script")

                # Approve and execute
                ctx_ok = ToolExecutionContext(
                    agent=coder,
                    channel_id="team-general",
                    job_id=job["id"],
                    workspace_override=ws,
                    approved_actions={r1["approval_key"]},
                )
                r2 = await ctx_ok.execute("run_data_script", {"script_path": "plot_chart.py"})
                self.assertTrue(r2["ok"])
                self.assertIn("CHART_OK", r2["stdout"])
                art_paths = [a["path"] for a in ctx_ok.created_artifacts]
                self.assertIn("chart.png", art_paths)

        asyncio.run(_run())
        logs = db.list_audit_logs(run_id=job["id"], limit=10)
        wait_log = next(l for l in logs if l["tool_name"] == "run_data_script" and l["result_status"] == "waiting_approval")
        self.assertEqual(wait_log["risk_level"], "HIGH")

    # 32. Multimodal Vision (_collect_vision_images, _call_gemini, and _call_openai_compat fallback)
    def test_multimodal_vision_payload_and_openai_fallback(self):
        ws = self._tmp_path / "ws_vision"
        ws.mkdir()
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00"
            b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        (ws / "shot.png").write_bytes(png_bytes)
        (self._tmp_path / "outside.png").write_bytes(png_bytes)

        history = [
            {
                "sender_type": "user",
                "sender_name": "Sếp",
                "content": "Xem giúp ảnh lỗi này",
                "artifacts": [
                    {"path": "shot.png"},
                    {"path": "../outside.png"},
                    {"path": "notes.txt"},
                ],
            }
        ]

        imgs = _collect_vision_images(history, workspace_override=ws)
        self.assertEqual(len(imgs), 1)
        self.assertEqual(imgs[0]["path"], "shot.png")
        self.assertEqual(imgs[0]["mime_type"], "image/png")

        captured_gemini_kwargs = {}

        class _FakeGeminiInteraction:
            id = "inter-1"
            output_text = "Đã thấy lỗi trong ảnh shot.png."
            steps = []
            usage = None

        class _FakeGeminiClient:
            def __init__(self, api_key=None):
                self.interactions = MagicMock()
                self.interactions.create.side_effect = self._create

            def _create(self, **kwargs):
                captured_gemini_kwargs.update(kwargs)
                return _FakeGeminiInteraction()

        agent_gem = {
            "id": "coder",
            "name": "Kiên",
            "provider": "gemini",
            "model": "gemini-3.8-flash",
            "daily_token_limit": 500000,
            "daily_request_limit": 100,
        }
        ctx_gem = ToolExecutionContext(agent=agent_gem, channel_id="team-general", workspace_override=ws)

        async def _run_gem():
            with (
                _patch_env({"GEMINI_API_KEY": "fake-gem-key"}),
                patch("backend.llm_gateway.genai.Client", _FakeGeminiClient),
            ):
                return await _call_gemini(agent_gem, "gemini-3.8-flash", "sys", history, ctx_gem)

        gem_res = asyncio.run(_run_gem())
        self.assertEqual(gem_res.text, "Đã thấy lỗi trong ảnh shot.png.")
        inp = captured_gemini_kwargs.get("input")
        self.assertIsInstance(inp, list)
        self.assertEqual(inp[0]["type"], "text")
        self.assertEqual(inp[1]["type"], "image")
        self.assertEqual(inp[1]["mime_type"], "image/png")
        self.assertEqual(inp[1]["data"], imgs[0]["data"])

        # OpenAI-compat multimodal fallback when provider returns 400 on image_url
        posted_payloads = []

        class _FakeResp:
            def __init__(self, status_code: int, body: dict):
                self.status_code = status_code
                self._body = body
                self.text = json.dumps(body)

            def json(self):
                return self._body

        class _FakeOpenAIClient:
            is_closed = False

            async def post(self, url, headers=None, json=None):
                posted_payloads.append(json)
                if len(posted_payloads) == 1:
                    return _FakeResp(400, {"error": {"message": "image_url not supported"}})
                return _FakeResp(
                    200,
                    {
                        "usage": {"prompt_tokens": 15, "completion_tokens": 8},
                        "choices": [{"message": {"role": "assistant", "content": "Fallback text ok"}}],
                    },
                )

        agent_groq = {
            "id": "coder",
            "name": "Kiên",
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "daily_token_limit": 500000,
            "daily_request_limit": 100,
        }
        ctx_groq = ToolExecutionContext(agent=agent_groq, channel_id="team-general", workspace_override=ws)

        async def _run_oai():
            with (
                _patch_env({"GROQ_API_KEY": "fake-groq-key"}),
                patch("backend.llm_gateway._get_http_client", return_value=_FakeOpenAIClient()),
            ):
                return await _call_openai_compat(
                    agent_groq, "groq", "llama-3.3-70b-versatile", "sys", history, ctx_groq, max_tool_rounds=0
                )

        oai_res = asyncio.run(_run_oai())
        self.assertEqual(len(posted_payloads), 2)
        self.assertIsInstance(posted_payloads[0]["messages"][1]["content"], list)
        self.assertIsInstance(posted_payloads[1]["messages"][1]["content"], str)
        self.assertEqual(oai_res.text, "Fallback text ok")

    # 33. POST /api/channels/{id}/messages with attachments validates safe workspace paths
    def test_send_message_with_attachments_filters_traversal(self):
        ws = self._tmp_path / "ws_msg_att"
        ws.mkdir()
        (ws / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (self._tmp_path / "secret.env").write_text("KEY=123", encoding="utf-8")

        headers = {"X-Session-Token": SESSION_TOKEN}
        mock_turn = AsyncMock(return_value=None)
        with (
            patch("backend.tools.get_workspace_dir", return_value=ws),
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.orchestrator.get_workspace_dir", return_value=ws),
            patch.object(orchestrator, "_run_conversation_turn", mock_turn),
        ):
            res = self.client.post(
                "/api/channels/team-general/messages",
                json={
                    "content": "Phân tích giúp chart.png",
                    "attachments": [
                        {"path": "chart.png"},
                        {"path": "../secret.env"},
                        {"path": "does_not_exist.png"},
                    ],
                },
                headers=headers,
            )
            self.assertEqual(res.status_code, 200)
            arts = res.json()["message"]["artifacts"]
            self.assertEqual(len(arts), 1)
            self.assertEqual(arts[0]["path"], "chart.png")

    # 34. Role defaults & owned_paths enforcement for export_docx_report and query_dataset_sql
    def test_new_tools_role_defaults_and_owned_paths(self):
        self.assertEqual(len(TOOL_CATALOG), 26)
        self.assertIn("read_document", DEFAULT_ROLE_TOOLS["leader"])
        self.assertIn("query_dataset_sql", DEFAULT_ROLE_TOOLS["research"])
        self.assertIn("export_docx_report", DEFAULT_ROLE_TOOLS["content"])
        self.assertIn("run_data_script", DEFAULT_ROLE_TOOLS["coder"])
        self.assertNotIn("run_data_script", DEFAULT_ROLE_TOOLS["research"])

        coder = db.get_agent("coder")
        contract = {"owned_paths": ["reports"]}

        deny_docx = evaluate_tool_permission(
            coder,
            "export_docx_report",
            {"path": "src/leak.docx", "title": "T", "markdown_content": "x"},
            task_contract=contract,
        )
        self.assertEqual(deny_docx.decision, "deny")

        allow_docx = evaluate_tool_permission(
            coder,
            "export_docx_report",
            {"path": "reports/ok.docx", "title": "T", "markdown_content": "x"},
            task_contract=contract,
        )
        self.assertEqual(allow_docx.decision, "allow")

        deny_docx_stem = evaluate_tool_permission(
            coder,
            "export_docx_report",
            {"path": "reports", "title": "T", "markdown_content": "x"},
            task_contract=contract,
        )
        self.assertEqual(deny_docx_stem.decision, "deny")

        allow_docx_no_ext = evaluate_tool_permission(
            coder,
            "export_docx_report",
            {"path": "reports/summary", "title": "T", "markdown_content": "x"},
            task_contract=contract,
        )
        self.assertEqual(allow_docx_no_ext.decision, "allow")

        deny_sql_exp = evaluate_tool_permission(
            coder,
            "query_dataset_sql",
            {"sql_query": "SELECT 1", "export_rel_path": "data/out.csv"},
            task_contract=contract,
        )
        self.assertEqual(deny_sql_exp.decision, "deny")

        allow_sql_no_exp = evaluate_tool_permission(
            coder,
            "query_dataset_sql",
            {"sql_query": "SELECT 1"},
            task_contract=contract,
        )
        self.assertEqual(allow_sql_no_exp.decision, "allow")

    # 35. Phase 4: Media status + Pillow image transform API & path traversal guard
    def test_media_status_and_transform_api(self):
        from PIL import Image

        ws = self._tmp_path / "ws_media_transform"
        ws.mkdir()
        src_img = Image.new("RGB", (200, 100), color=(30, 120, 220))
        src_img.save(ws / "input.png", format="PNG")

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            st_res = self.client.get("/api/media/status", headers=headers)
            self.assertEqual(st_res.status_code, 200)
            st_data = st_res.json()
            self.assertTrue(st_data["pillow_available"])
            self.assertEqual(st_data["image_model"], "gemini-nano-banana-2.1")
            self.assertEqual(st_data["tts_model"], "gemini-3.8-flash-tts")
            self.assertIn("resize", st_data["supported_image_actions"])
            self.assertIn("trim", st_data["supported_ffmpeg_ops"])

            tr_res = self.client.post(
                "/api/media/transform",
                json={
                    "input_path": "input.png",
                    "output_path": "assets/resized.webp",
                    "action": "resize",
                    "params": {"width": 100, "height": 50, "keep_aspect": False},
                },
                headers=headers,
            )
            self.assertEqual(tr_res.status_code, 200)
            tr_data = tr_res.json()
            self.assertTrue(tr_data["ok"])
            self.assertEqual(tr_data["dimensions"], [100, 50])
            self.assertEqual(tr_data["artifact"]["path"], "assets/resized.webp")
            out_file = ws / "assets" / "resized.webp"
            self.assertTrue(out_file.is_file())
            with Image.open(out_file) as out_im:
                self.assertEqual(out_im.format, "WEBP")
                self.assertEqual(out_im.size, (100, 50))

            bad_res = self.client.post(
                "/api/media/transform",
                json={
                    "input_path": "input.png",
                    "output_path": "../evil.png",
                    "action": "resize",
                    "params": {"width": 50},
                },
                headers=headers,
            )
            self.assertEqual(bad_res.status_code, 400)

    # 36. Phase 4: generate_image, generate_speech_tts (mocked Gemini) & /api/files/raw audio headers
    def test_media_generate_image_tts_and_raw_audio_headers(self):
        import base64

        ws = self._tmp_path / "ws_media_ai"
        ws.mkdir()

        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00"
            b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        wav_bytes = b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80>\x00\x00\x00}\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"

        calls = []

        class _FakeOutputPart:
            def __init__(self, b64: str):
                self.data = b64

        class _FakeInteraction:
            def __init__(self, *, img_b64: str = "", audio_b64: str = ""):
                self.output_image = _FakeOutputPart(img_b64) if img_b64 else None
                self.output_audio = _FakeOutputPart(audio_b64) if audio_b64 else None
                self.steps = []
                self.usage = None

        class _FakeGenAIClient:
            def __init__(self, api_key=None, http_options=None):
                self.interactions = MagicMock()
                self.interactions.create.side_effect = self._create

            def _create(self, **kwargs):
                calls.append(kwargs)
                if kwargs.get("model") == "gemini-nano-banana-2.1":
                    return _FakeInteraction(img_b64=base64.b64encode(png_bytes).decode("ascii"))
                return _FakeInteraction(audio_b64=base64.b64encode(wav_bytes).decode("ascii"))

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            _patch_env({"GEMINI_API_KEY": "fake-media-key"}),
            patch("backend.media_tools.genai.Client", _FakeGenAIClient),
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
        ):
            img_res = self.client.post(
                "/api/media/generate-image",
                json={"prompt": "A minimalist architectural poster", "output_path": "assets/hero.png", "aspect_ratio": "16:9"},
                headers=headers,
            )
            self.assertEqual(img_res.status_code, 200)
            self.assertTrue(img_res.json()["ok"])
            self.assertEqual(img_res.json()["model"], "gemini-nano-banana-2.1")
            self.assertEqual(img_res.json()["artifact"]["path"], "assets/hero.png")
            self.assertEqual((ws / "assets" / "hero.png").read_bytes(), png_bytes)

            tts_res = self.client.post(
                "/api/media/tts",
                json={"text": "Xin chào Crew Studio", "output_path": "assets/voiceover.wav", "voice": "Kore"},
                headers=headers,
            )
            self.assertEqual(tts_res.status_code, 200)
            self.assertTrue(tts_res.json()["ok"])
            self.assertEqual(tts_res.json()["model"], "gemini-3.8-flash-tts")
            self.assertEqual(tts_res.json()["artifact"]["path"], "assets/voiceover.wav")
            self.assertEqual((ws / "assets" / "voiceover.wav").read_bytes(), wav_bytes)

            raw_wav = self.client.get("/api/files/raw", params={"path": "assets/voiceover.wav"}, headers=headers)
            self.assertEqual(raw_wav.status_code, 200)
            self.assertTrue(raw_wav.headers.get("content-type", "").startswith("audio/wav"))
            self.assertEqual(raw_wav.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(raw_wav.headers.get("cache-control"), "no-store")
            self.assertNotIn("attachment", raw_wav.headers.get("content-disposition", "").lower())

            # Verify ToolExecutionContext appends artifacts for media tools
            content_agent = db.get_agent("content")
            ctx = ToolExecutionContext(agent=content_agent, channel_id="team-general", workspace_override=ws)

            async def _run_ctx():
                with patch.object(db, "get_all_settings", return_value={"paused": False}):
                    r_img = await ctx.execute("generate_image", {"prompt": "Icon", "output_path": "assets/icon"})
                    r_tts = await ctx.execute("generate_speech_tts", {"text": "Hello", "output_path": "assets/clip"})
                    return r_img, r_tts

            r_img, r_tts = asyncio.run(_run_ctx())
            self.assertTrue(r_img["ok"])
            self.assertTrue(r_tts["ok"])
            art_paths = [a["path"] for a in ctx.created_artifacts]
            self.assertIn("assets/icon.png", art_paths)
            self.assertIn("assets/clip.wav", art_paths)

        called_models = [c.get("model") for c in calls]
        self.assertEqual(called_models.count("gemini-nano-banana-2.1"), 2)
        self.assertEqual(called_models.count("gemini-3.8-flash-tts"), 2)

    # 37. Phase 4: Permission Engine (roles, HIGH approval gate on ffmpeg, owned_paths stem bypass guard)
    def test_phase4_permission_engine_roles_owned_paths_and_ffmpeg_gate(self):
        self.assertIn("generate_image", DEFAULT_ROLE_TOOLS["leader"])
        self.assertIn("transform_image", DEFAULT_ROLE_TOOLS["leader"])
        self.assertIn("generate_speech_tts", DEFAULT_ROLE_TOOLS["content"])
        self.assertIn("transform_image", DEFAULT_ROLE_TOOLS["custom"])
        for tool_name in ("transform_image", "generate_image", "generate_speech_tts", "process_media_ffmpeg"):
            self.assertIn(tool_name, DEFAULT_ROLE_TOOLS["coder"])

        ws = self._tmp_path / "ws_perm_media"
        ws.mkdir()
        coder = db.get_agent("coder")
        self.assertIsNotNone(coder)

        contract = {"owned_paths": ["assets"]}
        # Stem bypass must be denied after normalizing default .png / .wav extensions
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "generate_image",
                {"prompt": "logo", "output_path": "assets"},
                task_contract=contract,
            ).decision,
            "deny",
        )
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "generate_image",
                {"prompt": "logo", "output_path": "assets/banner"},
                task_contract=contract,
            ).decision,
            "allow",
        )
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "generate_speech_tts",
                {"text": "hi", "output_path": "assets"},
                task_contract=contract,
            ).decision,
            "deny",
        )
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "generate_speech_tts",
                {"text": "hi", "output_path": "assets/narration"},
                task_contract=contract,
            ).decision,
            "allow",
        )
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "transform_image",
                {"input_path": "assets/a.png", "output_path": "other/b.png", "action": "resize"},
                task_contract=contract,
            ).decision,
            "deny",
        )
        self.assertEqual(
            evaluate_tool_permission(
                coder,
                "process_media_ffmpeg",
                {"operation": "trim", "input_files": ["assets/v.mp4"], "output_path": "other/clip.mp4"},
                task_contract=contract,
            ).decision,
            "deny",
        )

        # process_media_ffmpeg requires HIGH approval and respects approval_key
        job = db.create_job("team-general", title="FFmpeg approval gate", current_agent_id="coder")
        ctx = ToolExecutionContext(agent=coder, channel_id="team-general", job_id=job["id"], workspace_override=ws)

        async def _try_ffmpeg():
            with patch.object(db, "get_all_settings", return_value={"paused": False}):
                return await ctx.execute(
                    "process_media_ffmpeg",
                    {"operation": "trim", "input_files": ["raw.mp4"], "output_path": "out/clip.mp4"},
                )

        res = asyncio.run(_try_ffmpeg())
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "waiting_approval")
        self.assertTrue(res["approval_key"].startswith("media_ffmpeg:trim:out/clip.mp4:"))

        logs = db.list_audit_logs(run_id=job["id"], limit=10)
        ff_log = next(l for l in logs if l["tool_name"] == "process_media_ffmpeg")
        self.assertEqual(ff_log["risk_level"], "HIGH")
        self.assertEqual(ff_log["result_status"], "waiting_approval")

        approved_decision = evaluate_tool_permission(
            coder,
            "process_media_ffmpeg",
            {"operation": "trim", "input_files": ["raw.mp4"], "output_path": "out/clip.mp4"},
            approved_actions={res["approval_key"]},
        )
        self.assertEqual(approved_decision.decision, "allow")

    # 38. Phase 4: FFmpeg missing binary graceful response & build_ffmpeg_argv injection guards
    def test_media_ffmpeg_missing_binary_and_injection_guards(self):
        from backend.media_tools import build_ffmpeg_argv

        ws = self._tmp_path / "ws_ffmpeg"
        ws.mkdir()
        (ws / "video.mp4").write_bytes(b"fake-mp4")

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
            patch("backend.media_tools.shutil.which", return_value=None),
        ):
            res = self.client.post(
                "/api/media/ffmpeg",
                json={
                    "operation": "trim",
                    "input_files": ["video.mp4"],
                    "output_path": "out/clip.mp4",
                    "options": {"start_sec": 0, "duration_sec": 5},
                    "async_queue": False,
                },
                headers=headers,
            )
            self.assertEqual(res.status_code, 200)
            result = res.json()["result"]
            self.assertFalse(result["ok"])
            self.assertTrue(result["ffmpeg_missing"])
            self.assertIn("winget", result["install_hint"])

            # Traversal rejected before queuing
            bad_res = self.client.post(
                "/api/media/ffmpeg",
                json={
                    "operation": "trim",
                    "input_files": ["../secret.mp4"],
                    "output_path": "out/clip.mp4",
                    "async_queue": True,
                },
                headers=headers,
            )
            self.assertEqual(bad_res.status_code, 400)

        # build_ffmpeg_argv rejects invalid operations and unsafe filter characters
        with self.assertRaises(ValueError):
            build_ffmpeg_argv("ffmpeg", "exec_shell", [ws / "video.mp4"], ws / "out.mp4", {})
        with self.assertRaises(ValueError):
            build_ffmpeg_argv(
                "ffmpeg",
                "burn_subtitles",
                [ws / "video.mp4", ws / "sub;evil.srt"],
                ws / "out.mp4",
                {},
            )
        with self.assertRaises(ValueError):
            build_ffmpeg_argv(
                "ffmpeg",
                "compress",
                [ws / "video.mp4"],
                ws / "out.mp4",
                {"max_width": 301},
            )

    # 39. Phase 4: Workflow Templates CRUD + 5 built-ins + delete protection + run in demo_mode
    def test_workflow_templates_crud_and_run_demo_mode(self):
        ws = self._tmp_path / "ws_tpl"
        ws.mkdir()
        db.update_settings({"demo_mode": True})

        headers = {"X-Session-Token": SESSION_TOKEN}
        with (
            patch("backend.main.get_workspace_dir", return_value=ws),
            patch("backend.tools.get_workspace_dir", return_value=ws),
            patch("backend.orchestrator.get_workspace_dir", return_value=ws),
        ):
            list_res = self.client.get("/api/templates", headers=headers)
            self.assertEqual(list_res.status_code, 200)
            builtins = list_res.json()["templates"]
            self.assertEqual(len(builtins), 6)
            self.assertTrue(all(t["is_builtin"] for t in builtins))

            # Built-in template cannot be deleted
            del_builtin = self.client.delete("/api/templates/tpl-code-test-review", headers=headers)
            self.assertEqual(del_builtin.status_code, 400)

            # Create custom template
            create_res = self.client.post(
                "/api/templates",
                json={
                    "name": "Video Promo Pipeline",
                    "description": "Tạo ảnh và voiceover quảng bá",
                    "workflow_type": "campaign",
                    "use_worktree": False,
                    "prompt_template": "Triển khai chiến dịch: {goal}",
                    "steps": ["Viết script", "Tạo ảnh", "Xuất audio"],
                    "category": "media",
                },
                headers=headers,
            )
            self.assertEqual(create_res.status_code, 200)
            tpl = create_res.json()["template"]
            self.assertFalse(tpl["is_builtin"])
            self.assertEqual(tpl["category"], "media")

            # Update custom template
            patch_res = self.client.patch(
                f"/api/templates/{tpl['id']}",
                json={"name": "Video Promo V2", "steps": ["Script", "Render"]},
                headers=headers,
            )
            self.assertEqual(patch_res.status_code, 200)
            self.assertEqual(patch_res.json()["template"]["name"], "Video Promo V2")
            self.assertEqual(patch_res.json()["template"]["steps"], ["Script", "Render"])

            # Run template in demo_mode with mocked turn so no background task leaks past tearDown
            mock_turn = AsyncMock(return_value=None)
            with patch.object(orchestrator, "_run_conversation_turn", mock_turn):
                run_res = self.client.post(
                    f"/api/templates/{tpl['id']}/run",
                    json={
                        "channel_id": "team-general",
                        "goal": "Ra mắt tính năng Media Studio",
                        "context_note": "Tông giọng thân thiện",
                    },
                    headers=headers,
                )
            self.assertEqual(run_res.status_code, 200)
            msg = run_res.json()["message"]
            self.assertIn("Ra mắt tính năng Media Studio", msg["content"])
            self.assertIn("Tông giọng thân thiện", msg["content"])
            self.assertIn("Checklist các bước thực hiện:", msg["content"])
            self.assertEqual(run_res.json()["template"]["id"], tpl["id"])

            # Delete custom template
            del_res = self.client.delete(f"/api/templates/{tpl['id']}", headers=headers)
            self.assertEqual(del_res.status_code, 200)
            self.assertEqual(self.client.delete(f"/api/templates/{tpl['id']}", headers=headers).status_code, 404)

    # 40. QA/SEC-01: Subprocess environment allowlist blocks secrets and arbitrary host vars
    def test_sanitized_subprocess_env_allowlist(self):
        from backend.security import SAFE_SUBPROCESS_ENV_KEYS, SECRET_ENV_KEYS

        self.assertIn("GEMINI_API_KEY", SECRET_ENV_KEYS)
        self.assertIn("PATH", SAFE_SUBPROCESS_ENV_KEYS)

        fake_env = {
            "PATH": r"C:\Windows\System32" if os.name == "nt" else "/usr/bin",
            "PYTHONUTF8": "1",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GITHUB_TOKEN": "ghp_secret",
            "DATABASE_URL": "postgres://user:pass@localhost/db",
            "GEMINI_API_KEY": "gem-secret",
            "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
            "HTTP_PROXY": "http://127.0.0.1:8888",
        }
        if os.name == "nt":
            fake_env["SYSTEMROOT"] = r"C:\Windows"

        with patch("backend.security.os.environ", fake_env):
            env = build_sanitized_subprocess_env()
            self.assertEqual(env.get("PATH"), fake_env["PATH"])
            self.assertEqual(env.get("PYTHONUTF8"), "1")
            if os.name == "nt":
                self.assertEqual(env.get("SYSTEMROOT"), r"C:\Windows")
            for blocked in (
                "AWS_SECRET_ACCESS_KEY",
                "GITHUB_TOKEN",
                "DATABASE_URL",
                "GEMINI_API_KEY",
                "SSH_AUTH_SOCK",
                "HTTP_PROXY",
            ):
                self.assertNotIn(blocked, env)

        if os.name == "nt":
            mixed_case_env = {
                "Path": r"C:\Windows\System32",
                "SystemRoot": r"C:\Windows",
                "AWS_SECRET_ACCESS_KEY": "aws-secret",
            }
            with patch("backend.security.os.environ", mixed_case_env):
                env_mixed = build_sanitized_subprocess_env()
                self.assertEqual(env_mixed.get("Path"), r"C:\Windows\System32")
                self.assertEqual(env_mixed.get("SystemRoot"), r"C:\Windows")
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", env_mixed)

    # 41. SEC-02 & ARC-02: Streaming upload byte limit (Content-Length + chunk stream) & DB-error cleanup
    def test_upload_streaming_limit_and_db_error_cleanup(self):
        import backend.main as main_mod
        from fastapi import HTTPException

        ws = self._tmp_path / "ws_upload"
        ws.mkdir()
        headers = {"X-Session-Token": SESSION_TOKEN, "X-File-Name": "sample.bin"}

        with (
            patch.object(main_mod, "_MAX_UPLOAD_BYTES", 1024),
            patch("backend.main.get_workspace_dir", return_value=ws),
        ):
            # 1) Rejected via body/Content-Length > limit
            oversized = b"A" * 1025
            res_cl = self.client.post(
                "/api/files/upload",
                content=oversized,
                headers={**headers, "Content-Type": "application/octet-stream"},
            )
            self.assertEqual(res_cl.status_code, 413)

            # 2) Streaming rejection stops consuming chunks immediately without Content-Length
            consumed_chunks = 0

            class _FakeStreamingRequest:
                def __init__(self):
                    self.headers = {"content-type": "application/octet-stream", "x-file-name": "stream.bin"}

                async def stream(self):
                    nonlocal consumed_chunks
                    for _ in range(10):
                        consumed_chunks += 1
                        yield b"B" * 400

            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(main_mod.api_upload_file(_FakeStreamingRequest()))
            self.assertEqual(ctx.exception.status_code, 413)
            self.assertEqual(consumed_chunks, 3)

            # 3) DB error after _save_bytes removes orphaned file before re-raising
            with patch.object(db, "create_upload", side_effect=RuntimeError("db failure")):
                with self.assertRaises(RuntimeError):
                    self.client.post(
                        "/api/files/upload",
                        content=b"hello-world",
                        headers={**headers, "Content-Type": "application/octet-stream"},
                    )
            uploads_dir = ws / "_uploads"
            leftover = list(uploads_dir.glob("*")) if uploads_dir.exists() else []
            self.assertEqual(leftover, [])

    # 42. OPS-04: get_allowed_origins respects PUBLIC_APP_PORT and ALLOWED_ORIGINS
    def test_get_allowed_origins_respects_public_port_and_allowed_origins(self):
        from backend.security import get_allowed_origins, is_allowed_origin

        with _patch_env(
            {
                "APP_PORT": "8899",
                "PUBLIC_APP_PORT": "9988",
                "ALLOWED_ORIGINS": (
                    "https://studio.example.com/app, http://127.0.0.1:4173/, "
                    "https://user:pass@evil.example.com, http://@evil2.example.com, "
                    "http://:8080, javascript:alert(1), invalid-url"
                ),
                "ALLOW_DEV_ORIGINS": "0",
            },
        ):
            origins = get_allowed_origins()
            self.assertIn("http://localhost:8899", origins)
            self.assertIn("http://localhost:9988", origins)
            self.assertIn("http://127.0.0.1:9988", origins)
            self.assertIn("https://studio.example.com", origins)
            self.assertIn("http://127.0.0.1:4173", origins)
            self.assertNotIn("javascript:alert(1)", origins)
            self.assertFalse(any("evil.example.com" in o or "evil2.example.com" in o for o in origins))
            self.assertNotIn("http://:8080", origins)

            self.assertTrue(is_allowed_origin("http://localhost:9988"))
            self.assertTrue(is_allowed_origin("https://studio.example.com"))
            self.assertFalse(is_allowed_origin("https://evil.example.com"))
            self.assertFalse(is_allowed_origin("javascript:alert(1)"))

        # Unicode superscript port must not raise ValueError
        with _patch_env(
            {"APP_PORT": "8899", "PUBLIC_APP_PORT": "²", "ALLOWED_ORIGINS": ""},
        ):
            origins_unicode = get_allowed_origins()
            self.assertIn("http://localhost:8899", origins_unicode)

    # 43. QA-05: Input validation rejects empty/whitespace strings on Create/Update models, allows None on Update
    def test_qa05_model_validation_and_query_limit_bounds(self):
        from pydantic import ValidationError
        from backend.models import (
            AgentCreate,
            AgentUpdate,
            TaskCreate,
            WorkflowTemplateCreate,
            WorkflowTemplateUpdate,
        )

        headers = {"X-Session-Token": SESSION_TOKEN}

        # Create a valid task, then test PATCH with empty/whitespace vs valid/omitted title
        t_res = self.client.post("/api/tasks", json={"title": "Initial Task"}, headers=headers)
        self.assertEqual(t_res.status_code, 200)
        task_id = t_res.json()["task"]["id"]

        self.assertEqual(self.client.post("/api/tasks", json={"title": "   "}, headers=headers).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/tasks/{task_id}", json={"title": ""}, headers=headers).status_code, 422)
        self.assertEqual(self.client.patch(f"/api/tasks/{task_id}", json={"title": "   \t\n "}, headers=headers).status_code, 422)

        # Omitting title (None) and updating valid title must succeed
        ok_omit = self.client.patch(f"/api/tasks/{task_id}", json={"description": "Only desc"}, headers=headers)
        self.assertEqual(ok_omit.status_code, 200)
        self.assertEqual(ok_omit.json()["task"]["title"], "Initial Task")

        ok_title = self.client.patch(f"/api/tasks/{task_id}", json={"title": "  Renamed Task  "}, headers=headers)
        self.assertEqual(ok_title.status_code, 200)
        self.assertEqual(ok_title.json()["task"]["title"], "Renamed Task")

        # AgentUpdate / AgentCreate validation
        with self.assertRaises(ValidationError):
            TaskCreate(title="   ")
        with self.assertRaises(ValidationError):
            AgentCreate(id="custom1", name="   ")
        with self.assertRaises(ValidationError):
            AgentUpdate(name="")
        with self.assertRaises(ValidationError):
            AgentUpdate(name="   ")
        self.assertIsNone(AgentUpdate().name)
        self.assertEqual(
            self.client.patch("/api/agents/coder", json={"name": "   "}, headers=headers).status_code,
            422,
        )
        self.assertEqual(
            self.client.patch("/api/agents/coder", json={"role_title": "Senior Dev"}, headers=headers).status_code,
            200,
        )

        # WorkflowTemplateCreate / WorkflowTemplateUpdate validation
        with self.assertRaises(ValidationError):
            WorkflowTemplateCreate(name="  ", prompt_template="Valid {goal}")
        with self.assertRaises(ValidationError):
            WorkflowTemplateCreate(name="Valid", prompt_template="   ")
        with self.assertRaises(ValidationError):
            WorkflowTemplateUpdate(name="")
        with self.assertRaises(ValidationError):
            WorkflowTemplateUpdate(name="   ")
        with self.assertRaises(ValidationError):
            WorkflowTemplateUpdate(prompt_template="")
        with self.assertRaises(ValidationError):
            WorkflowTemplateUpdate(prompt_template="  \n ")
        tpl_none = WorkflowTemplateUpdate(description="Only desc")
        self.assertIsNone(tpl_none.name)
        self.assertIsNone(tpl_none.prompt_template)

        # Query limit bounds on /api/runs and sibling list endpoints
        self.assertEqual(self.client.get("/api/runs?limit=0", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/runs?limit=99999", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/runs?limit=10", headers=headers).status_code, 200)
        self.assertEqual(self.client.get("/api/jobs?limit=0", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/jobs?limit=99999", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/audit?limit=0", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/audit?limit=99999", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/bg-jobs?limit=0", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/bg-jobs?limit=99999", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/channels/team-general/messages?limit=0", headers=headers).status_code, 422)
        self.assertEqual(self.client.get("/api/channels/team-general/messages?limit=99999", headers=headers).status_code, 422)

    # 44. OPS-02 & OPS-05: Deep /api/health probe & BackgroundJobWorker cancel_event / logging
    def test_ops02_health_deep_probe_and_worker_cancel_event(self):
        res_ok = self.client.get("/api/health")
        self.assertEqual(res_ok.status_code, 200)
        body_ok = res_ok.json()
        self.assertEqual(body_ok["status"], "ok")
        self.assertTrue(body_ok["db_ok"])
        self.assertIsInstance(body_ok["worker_running"], bool)
        self.assertIn("workspace", body_ok)
        self.assertIn("providers", body_ok)

        with patch.object(db, "get_conn", side_effect=RuntimeError("db unreachable")):
            res_deg = self.client.get("/api/health")
        self.assertEqual(res_deg.status_code, 200)
        body_deg = res_deg.json()
        self.assertEqual(body_deg["status"], "degraded")
        self.assertFalse(body_deg["db_ok"])
        self.assertIsInstance(body_deg["worker_running"], bool)

        # Worker cancel_event + cancelled result handling + is_running
        async def _test_worker():
            worker = BackgroundJobWorker()
            self.assertFalse(worker.is_running)
            seen_events = []

            async def _handler(job, report_progress):
                ev = worker.get_cancel_event(job["id"])
                seen_events.append(ev)
                await worker.cancel(job["id"])
                self.assertTrue(ev.is_set())
                return {"ok": False, "cancelled": True, "indexed_files": 1}

            worker.register_handler("rag_index", _handler)
            await worker.start()
            self.assertTrue(worker.is_running)
            try:
                bg = await worker.enqueue("rag_index", "Cancel test")
                for _ in range(50):
                    cur = db.get_bg_job(bg["id"])
                    if cur and cur["status"] not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.02)
                final = db.get_bg_job(bg["id"])
                self.assertIsNotNone(final)
                self.assertEqual(final["status"], "cancelled")
                self.assertEqual(len(seen_events), 1)
                self.assertNotIn(bg["id"], worker._cancel_events)
            finally:
                await worker.stop()
                self.assertFalse(worker.is_running)

        asyncio.run(_test_worker())

    # 45. Git worktree/snapshot must survive torn GIT_CONFIG_COUNT/KEY without GIT_CONFIG_VALUE_0
    def test_git_worktree_resilient_to_torn_git_config_env(self):
        repo = self._tmp_path / "ws_torn_git_env"
        repo.mkdir()
        (repo / "app.py").write_text("print('ok')\n", encoding="utf-8")

        with _patch_env(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.proxy",
                "GIT_CONFIG_VALUE_0": None,
            }
        ):
            clean_env = wt._build_git_env()
            self.assertNotIn("GIT_CONFIG_COUNT", clean_env)
            self.assertNotIn("GIT_CONFIG_KEY_0", clean_env)

            info = wt.init_git_repo(repo)
            self.assertTrue(info["is_git"])

            wt_info = wt.create_run_worktree(repo, "run-torn-env-1")
            self.assertTrue(Path(wt_info["worktree_path"]).exists())

            snap = wt.create_git_snapshot(repo, "run-torn-env-2")
            self.assertTrue(snap["ok"])
            self.assertTrue(snap["snapshot_ref"].startswith("refs/crew-snapshots/"))

            wt.discard_run_worktree(repo, wt_info["worktree_path"], wt_info["branch_name"])

        with _patch_env(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.proxy",
                "GIT_CONFIG_VALUE_0": "http://127.0.0.1:8080",
            }
        ):
            valid_env = wt._build_git_env()
            self.assertEqual(valid_env.get("GIT_CONFIG_COUNT"), "1")
            self.assertEqual(valid_env.get("GIT_CONFIG_KEY_0"), "http.proxy")
            self.assertEqual(valid_env.get("GIT_CONFIG_VALUE_0"), "http://127.0.0.1:8080")


if __name__ == "__main__":
    unittest.main()
