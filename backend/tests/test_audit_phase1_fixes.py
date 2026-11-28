import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend import config, database as db, media_tools, tools, worktree_manager as wt


def _init_temp_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "tester@local"], cwd=str(repo), check=True, capture_output=True)
    (repo / "tracked.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


class AuditPhase1FixesTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_cfg_db_path = config.DB_PATH
        test_db = Path(self._tmpdir.name) / "test_audit_phase1.db"
        db.DB_PATH = test_db
        config.DB_PATH = test_db
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db_path
        config.DB_PATH = self._orig_cfg_db_path
        self._tmpdir.cleanup()

    # ---------------- F01: Discard Worktree Safety ----------------

    def test_f01_discard_with_empty_worktree_path_never_deletes_cwd_or_repo(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f01_empty"
        _init_temp_git_repo(repo)
        wt_info = wt.create_run_worktree(repo, "run-f01-test")

        # Remove the secondary worktree normally, leaving only branch name
        wt.discard_run_worktree(repo, wt_info["worktree_path"], "")

        with patch("backend.worktree_manager.shutil.rmtree") as mock_rmtree:
            res = wt.discard_run_worktree(repo, "", wt_info["branch_name"])
            self.assertTrue(res["ok"])
            mock_rmtree.assert_not_called()
            # Both repo and CWD must remain untouched
            self.assertTrue((repo / "tracked.txt").exists())
            self.assertTrue(Path.cwd().exists())

    def test_f01_discard_rejects_main_repo_and_cwd_and_never_calls_rmtree(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f01_invalid"
        _init_temp_git_repo(repo)
        with patch("backend.worktree_manager.shutil.rmtree") as mock_rmtree:
            with self.assertRaises(ValueError):
                wt.discard_run_worktree(repo, str(repo), "main")
            with self.assertRaises(ValueError):
                wt.discard_run_worktree(repo, str(Path.cwd()), "main")
            mock_rmtree.assert_not_called()
            self.assertTrue((repo / "tracked.txt").exists())

    def test_f01_discard_stops_safely_when_git_remove_fails(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f01_gitfail"
        _init_temp_git_repo(repo)
        wt_info = wt.create_run_worktree(repo, "run-f01-fail")
        wt_path = Path(wt_info["worktree_path"])
        real_run_git = wt._run_git

        def _fake_run_git(cwd: Path, args: list[str], timeout: int = 25):
            if args[:2] == ["worktree", "remove"]:
                return 1, "", "simulated lock failure"
            return real_run_git(cwd, args, timeout)

        with patch("backend.worktree_manager._run_git", side_effect=_fake_run_git), \
             patch("backend.worktree_manager.shutil.rmtree") as mock_rmtree:
            with self.assertRaises(RuntimeError):
                wt.discard_run_worktree(repo, str(wt_path), wt_info["branch_name"])
            mock_rmtree.assert_not_called()
            self.assertTrue(wt_path.exists())

        # Clean up worktree before tmpdir teardown
        wt.discard_run_worktree(repo, str(wt_path), wt_info["branch_name"])

    # ---------------- F02: Snapshot Baseline Integrity ----------------

    def test_f02_snapshot_creation_fails_closed_if_metadata_write_fails(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f02_meta_fail"
        _init_temp_git_repo(repo)
        with patch("pathlib.Path.write_text", side_effect=OSError("disk full")):
            res = wt.create_git_snapshot(repo, "run-f02-meta")
            self.assertFalse(res["ok"])
            self.assertEqual(res["snapshot_ref"], "")

    def test_f02_rollback_aborts_when_metadata_missing_or_corrupt_preserving_user_files(self) -> None:
        repo = Path(self._tmpdir.name) / "repo_f02_rollback"
        _init_temp_git_repo(repo)
        user_untracked = repo / "user_notes.txt"
        user_untracked.write_text("important user notes\n", encoding="utf-8")

        snap = wt.create_git_snapshot(repo, "run-f02-rb")
        self.assertTrue(snap["ok"])
        ref = snap["snapshot_ref"]

        # Modify tracked file and corrupt metadata
        (repo / "tracked.txt").write_text("modified\n", encoding="utf-8")
        meta_path = wt._snapshot_meta_path(repo, ref)
        meta_path.write_text("{corrupt json", encoding="utf-8")

        with self.assertRaises(RuntimeError):
            wt.rollback_to_snapshot(repo, ref)
        # Must stop BEFORE mutating tracked or deleting untracked files
        self.assertTrue(user_untracked.exists())
        self.assertEqual((repo / "tracked.txt").read_text(encoding="utf-8"), "modified\n")

        # Also abort if metadata is completely missing
        meta_path.unlink()
        with self.assertRaises(RuntimeError):
            wt.rollback_to_snapshot(repo, ref)
        self.assertTrue(user_untracked.exists())
        self.assertEqual((repo / "tracked.txt").read_text(encoding="utf-8"), "modified\n")

    # ---------------- S01: Offline Mode Blocks Gemini Media ----------------

    def test_s01_offline_mode_blocks_gemini_image_and_tts(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_s01"
        ws.mkdir(parents=True, exist_ok=True)
        db.update_settings({"offline_mode": True})

        with patch.object(media_tools, "get_env_value", return_value="fake-gemini-key"), \
             patch.object(media_tools.genai, "Client") as mock_client:
            with self.assertRaises(RuntimeError) as img_ctx:
                media_tools.generate_image("A cat", workspace_override=ws)
            self.assertIn("100% Offline", str(img_ctx.exception))

            with self.assertRaises(RuntimeError) as tts_ctx:
                media_tools.generate_speech_tts("Xin chào", workspace_override=ws)
            self.assertIn("100% Offline", str(tts_ctx.exception))

            mock_client.assert_not_called()

    # ---------------- F04: Create-Only & Stale Save Conflict ----------------

    def test_f04_create_only_refuses_overwrite_and_stale_mtime_raises_conflict(self) -> None:
        ws = Path(self._tmpdir.name) / "ws_f04"
        ws.mkdir(parents=True, exist_ok=True)

        # Create initial file atomically
        created = tools.write_workspace_file("notes.md", "original content", workspace_override=ws, create_only=True)
        self.assertEqual(created["path"], "notes.md")

        # create_only on existing file MUST fail and preserve bytes
        with self.assertRaises(FileExistsError):
            tools.write_workspace_file("notes.md", "", workspace_override=ws, create_only=True)
        content_now, mtime1 = tools.read_workspace_file_with_meta("notes.md", workspace_override=ws)
        self.assertEqual(content_now, "original content")

        # Simulate concurrent external edit advancing mtime
        target = ws / "notes.md"
        target.write_text("agent updated content", encoding="utf-8")
        os.utime(target, (mtime1 + 5.0, mtime1 + 5.0))

        # Stale editor save using mtime1 MUST raise FileExistsError (HTTP 409)
        with self.assertRaises(FileExistsError):
            tools.write_workspace_file(
                "notes.md",
                "stale user edit",
                expected_mtime=mtime1,
                workspace_override=ws,
            )
        # Non-finite expected_mtime (NaN/inf) MUST be rejected
        with self.assertRaises(ValueError):
            tools.write_workspace_file(
                "notes.md",
                "nan edit",
                expected_mtime=float("nan"),
                workspace_override=ws,
            )
        self.assertEqual(tools.read_workspace_file("notes.md", workspace_override=ws), "agent updated content")


if __name__ == "__main__":
    unittest.main()
