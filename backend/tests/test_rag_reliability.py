import tempfile
import threading
import unittest
from pathlib import Path
from typing import List, Optional, Tuple
from unittest.mock import patch

import numpy as np

from backend import config
from backend import database as db
from backend import rag_service


def _det_embed(texts: List[str], model: str = "test-embed-v1", dim: int = 4) -> Tuple[List[Optional[bytes]], int, str]:
    blobs: List[Optional[bytes]] = []
    for txt in texts:
        vec = np.zeros(dim, dtype=np.float32)
        for i, ch in enumerate(txt.encode("utf-8")):
            vec[i % dim] += float((ch % 31) + 1)
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec = vec / norm
        else:
            vec[0] = 1.0
        blobs.append(vec.tobytes())
    return blobs, dim, model


class RagReliabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._tmp_path = Path(self._tmp_dir.name)
        self._temp_db = self._tmp_path / "test_rag.db"
        self._temp_env = self._tmp_path / ".env"
        self._temp_env.write_text("", encoding="utf-8")

        self._db_patch_1 = patch.object(db, "DB_PATH", self._temp_db)
        self._db_patch_2 = patch.object(config, "DB_PATH", self._temp_db)
        self._env_patch = patch.object(config, "ENV_PATH", self._temp_env)
        self._db_patch_1.start()
        self._db_patch_2.start()
        self._env_patch.start()
        db.init_db()
        rag_service.ensure_rag_schema()

    def tearDown(self) -> None:
        self._env_patch.stop()
        self._db_patch_2.stop()
        self._db_patch_1.stop()
        self._tmp_dir.cleanup()

    def test_qa02_backfill_unchanged_docs_and_offline_skip(self) -> None:
        ws = self._tmp_path / "ws_qa02"
        ws.mkdir(parents=True)
        (ws / "guide.md").write_text(
            "# Deployment Guide\nRun uvicorn server on port 8899 with local SQLite.\n",
            encoding="utf-8",
        )
        (ws / "notes.txt").write_text(
            "Architecture notes about background job workers and FTS5 indexing.\n",
            encoding="utf-8",
        )

        # 1. Index offline / without embeddings
        res1 = rag_service.index_workspace(ws, use_embeddings=False)
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["indexed_files"], 2)
        self.assertEqual(res1["embedding_mode"], "fts5-only")

        # 2. Offline re-index with use_embeddings=True when embed_texts returns no vectors:
        # Must stop on first backfill attempt and skip remaining unchanged docs cleanly.
        offline_calls = 0

        def _offline_embed(texts: List[str], allow_remote: bool = True):
            nonlocal offline_calls
            offline_calls += 1
            return [None] * len(texts), 0, ""

        with patch.object(rag_service, "embed_texts", side_effect=_offline_embed):
            res_offline = rag_service.index_workspace(ws, use_embeddings=True)

        self.assertTrue(res_offline["ok"])
        self.assertEqual(res_offline["indexed_files"], 0)
        self.assertEqual(res_offline["skipped_files"], 2)
        self.assertEqual(offline_calls, 1)

        # 3. Enable embeddings: unchanged docs lacking vectors must be backfilled
        with patch.object(
            rag_service,
            "embed_texts",
            side_effect=lambda texts, allow_remote=True: _det_embed(texts, model="test-embed-v1", dim=4),
        ):
            res2 = rag_service.index_workspace(ws, use_embeddings=True)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["indexed_files"], 2)
            self.assertEqual(res2["backfilled_files"], 2)
            self.assertEqual(res2["skipped_files"], 0)
            self.assertIn("test-embed-v1", res2["embedding_mode"])

            # Verify SQLite has vectors for all chunks
            with db.get_conn() as conn:
                rows = conn.execute(
                    "SELECT embedding_blob, embedding_dim, embedding_model FROM rag_chunks WHERE workspace_path = ?",
                    (str(ws.resolve()),),
                ).fetchall()
            self.assertGreaterEqual(len(rows), 2)
            for row in rows:
                self.assertIsNotNone(row["embedding_blob"])
                self.assertEqual(row["embedding_dim"], 4)
                self.assertEqual(row["embedding_model"], "test-embed-v1")

            # Verify search uses hybrid mode
            srch = rag_service.search_knowledge(ws, "uvicorn port 8899", top_k=5, use_embeddings=True)
            self.assertEqual(srch["mode"], "hybrid")
            self.assertTrue(srch["evidence_found"])

            # Re-running with same model skips unchanged docs with at most 1 probe
            probe_calls = 0

            def _same_model_embed(texts: List[str], allow_remote: bool = True):
                nonlocal probe_calls
                probe_calls += 1
                return _det_embed(texts, model="test-embed-v1", dim=4)

            with patch.object(rag_service, "embed_texts", side_effect=_same_model_embed):
                res_same = rag_service.index_workspace(ws, use_embeddings=True)
            self.assertEqual(res_same["indexed_files"], 0)
            self.assertEqual(res_same["skipped_files"], 2)
            self.assertEqual(probe_calls, 1)

        # 4. Model change: switching to test-embed-v2 re-embeds unchanged docs
        with patch.object(
            rag_service,
            "embed_texts",
            side_effect=lambda texts, allow_remote=True: _det_embed(texts, model="test-embed-v2", dim=4),
        ):
            res_v2 = rag_service.index_workspace(ws, use_embeddings=True)
        self.assertEqual(res_v2["indexed_files"], 2)
        self.assertEqual(res_v2["backfilled_files"], 2)
        self.assertIn("test-embed-v2", res_v2["embedding_mode"])

    def test_qa03_corrupt_pdf_reported_in_failed_files(self) -> None:
        ws = self._tmp_path / "ws_qa03"
        ws.mkdir(parents=True)
        (ws / "valid.md").write_text("# Valid Doc\nThis markdown file indexes cleanly.\n", encoding="utf-8")
        (ws / "broken.pdf").write_bytes(b"%PDF-1.4\nNOT_A_VALID_PDF_STREAM_CORRUPT_BYTES\x00\xff\xfe")

        progress_msgs: List[str] = []
        res = rag_service.index_workspace(
            ws,
            use_embeddings=False,
            progress_cb=lambda _pct, msg: progress_msgs.append(msg),
        )

        self.assertFalse(res["ok"])
        self.assertTrue(res.get("partial"))
        self.assertEqual(res["indexed_files"], 1)
        self.assertEqual(res["failed_count"], 1)
        self.assertEqual(len(res["failed_files"]), 1)
        self.assertEqual(res["failed_files"][0]["path"], "broken.pdf")
        self.assertTrue(bool(res["failed_files"][0]["error"]))
        self.assertTrue(any("1 tệp lỗi" in m for m in progress_msgs))

        # Valid doc must still be searchable
        srch = rag_service.search_knowledge(ws, "markdown file indexes cleanly", use_embeddings=False)
        self.assertTrue(srch["evidence_found"])
        self.assertEqual(srch["hits"][0]["rel_path"], "valid.md")

    def test_qa06_vector_search_refuses_cross_model_mixing(self) -> None:
        ws = self._tmp_path / "ws_qa06"
        ws.mkdir(parents=True)
        (ws / "spec.md").write_text(
            "# Spec\nQuantum ledger synchronization protocol v3.\n",
            encoding="utf-8",
        )

        with patch.object(
            rag_service,
            "embed_texts",
            side_effect=lambda texts, allow_remote=True: _det_embed(texts, model="model-a", dim=4),
        ):
            idx_res = rag_service.index_workspace(ws, use_embeddings=True)
        self.assertTrue(idx_res["ok"])

        # Query using model-b (same dim=4) must NOT mix vector spaces -> fall back to fts5
        with patch.object(
            rag_service,
            "embed_texts",
            side_effect=lambda texts, allow_remote=True: _det_embed(texts, model="model-b", dim=4),
        ):
            srch_mismatch = rag_service.search_knowledge(
                ws, "quantum ledger protocol", top_k=5, use_embeddings=True
            )
        self.assertEqual(srch_mismatch["mode"], "fts5")
        self.assertTrue(srch_mismatch["evidence_found"])

        # Query using matching model-a uses hybrid mode
        with patch.object(
            rag_service,
            "embed_texts",
            side_effect=lambda texts, allow_remote=True: _det_embed(texts, model="model-a", dim=4),
        ):
            srch_match = rag_service.search_knowledge(
                ws, "quantum ledger protocol", top_k=5, use_embeddings=True
            )
        self.assertEqual(srch_match["mode"], "hybrid")
        self.assertTrue(srch_match["evidence_found"])

    def test_qa04_benchmark_path_matching_no_false_positive_suffix(self) -> None:
        ws = self._tmp_path / "ws_qa04"
        (ws / "docs").mkdir(parents=True)
        (ws / "archivedreadme.md").write_text(
            "# Old\nUnique token zxq_archived_only_token_111.\n",
            encoding="utf-8",
        )
        (ws / "docs" / "readme.md").write_text(
            "# Docs\nUnique token zxq_nested_docs_token_222.\n",
            encoding="utf-8",
        )

        rag_service.index_workspace(ws, use_embeddings=False)

        bench_false_pos = rag_service.benchmark_rag(
            ws,
            [{"query": "zxq_archived_only_token_111", "expected_path": "readme.md"}],
            top_k=5,
        )
        self.assertEqual(bench_false_pos["recall_at_k"], 0.0)

        bench_nested_ok = rag_service.benchmark_rag(
            ws,
            [{"query": "zxq_nested_docs_token_222", "expected_path": "readme.md"}],
            top_k=5,
        )
        self.assertEqual(bench_nested_ok["recall_at_k"], 1.0)

    def test_ops05_index_workspace_cooperative_cancellation(self) -> None:
        ws = self._tmp_path / "ws_cancel"
        ws.mkdir(parents=True)
        (ws / "a.md").write_text("# Alpha\nFirst document content.\n", encoding="utf-8")
        (ws / "b.md").write_text("# Beta\nSecond document content.\n", encoding="utf-8")
        (ws / "c.md").write_text("# Gamma\nThird document content.\n", encoding="utf-8")

        # 1. Pre-set cancel_event stops immediately before indexing any file
        pre_ev = threading.Event()
        pre_ev.set()
        res_pre = rag_service.index_workspace(ws, use_embeddings=False, cancel_event=pre_ev)
        self.assertFalse(res_pre["ok"])
        self.assertTrue(res_pre["cancelled"])
        self.assertEqual(res_pre["indexed_files"], 0)
        self.assertEqual(res_pre["total_docs"], 0)

        # 2. Mid-run cancel_event triggered during first file prevents remaining files from indexing
        mid_ev = threading.Event()

        def _cancel_after_first(_pct: int, msg: str) -> None:
            if "(1/3)" in msg:
                mid_ev.set()

        res_mid = rag_service.index_workspace(
            ws,
            use_embeddings=False,
            progress_cb=_cancel_after_first,
            cancel_event=mid_ev,
        )
        self.assertFalse(res_mid["ok"])
        self.assertTrue(res_mid["cancelled"])
        self.assertEqual(res_mid["indexed_files"], 1)
        self.assertEqual(res_mid["total_docs"], 1)

        # 3. Complete FTS5 indexing for all 3 files, then cancel mid-backfill
        res_full = rag_service.index_workspace(ws, use_embeddings=False)
        self.assertTrue(res_full["ok"])
        self.assertEqual(res_full["total_docs"], 3)

        bf_ev = threading.Event()
        embed_calls = 0

        def _embed_and_cancel(texts: List[str], allow_remote: bool = True):
            nonlocal embed_calls
            embed_calls += 1
            if embed_calls == 1:
                bf_ev.set()
            return _det_embed(texts, model="cancel-embed-v1", dim=4)

        with patch.object(rag_service, "embed_texts", side_effect=_embed_and_cancel):
            res_bf = rag_service.index_workspace(ws, use_embeddings=True, cancel_event=bf_ev)

        self.assertFalse(res_bf["ok"])
        self.assertTrue(res_bf["cancelled"])
        self.assertEqual(res_bf["backfilled_files"], 1)
        self.assertEqual(embed_calls, 1)


if __name__ == "__main__":
    unittest.main()
