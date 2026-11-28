import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from backend import code_tools, config, database as db, llm_gateway, rag_service


class OfflineModeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_cfg_db_path = config.DB_PATH
        test_db = Path(self._tmpdir.name) / "test_offline.db"
        db.DB_PATH = test_db
        config.DB_PATH = test_db
        db.init_db()

    def tearDown(self) -> None:
        db.DB_PATH = self._orig_db_path
        config.DB_PATH = self._orig_cfg_db_path
        self._tmpdir.cleanup()

    def test_offline_mode_routes_cloud_agent_to_ollama_and_blocks_cloud_fallback(self) -> None:
        db.update_settings({"offline_mode": True, "offline_model": "qwen2.5:3b", "auto_fallback": True})
        cloud_agent = {
            "id": "research",
            "name": "An",
            "role": "research",
            "role_title": "Research",
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
            "fallback_provider": "gemini",
            "fallback_model": "gemini-3.5-flash-lite",
            "daily_token_limit": 100000,
            "daily_request_limit": 100,
            "allowed_tools": [],
        }

        fake_ok = llm_gateway.LLMResult(
            text="offline ok",
            provider="ollama",
            model="qwen2.5:3b",
            tokens_in=50,
            tokens_out=20,
            cost_usd=0.0,
        )

        with patch.object(llm_gateway, "_call_openai_compat", new=AsyncMock(return_value=fake_ok)) as mock_oai, \
             patch.object(llm_gateway, "_call_gemini", new=AsyncMock()) as mock_gem:
            res = asyncio.run(
                llm_gateway.invoke_agent_llm(
                    cloud_agent,
                    "system",
                    [{"sender_type": "user", "sender_name": "Sếp", "content": "hi"}],
                    tool_ctx=None,
                )
            )
            self.assertEqual(res.provider, "ollama")
            self.assertEqual(res.model, "qwen2.5:3b")
            mock_gem.assert_not_awaited()
            called_args = mock_oai.await_args.args
            self.assertEqual(called_args[1], "ollama")
            self.assertEqual(called_args[2], "qwen2.5:3b")

        # When primary Ollama fails in offline_mode, cloud fallback MUST NOT be called
        with patch.object(
            llm_gateway,
            "_call_openai_compat",
            new=AsyncMock(side_effect=llm_gateway.RateLimitError("ollama timeout")),
        ), patch.object(llm_gateway, "_call_gemini", new=AsyncMock()) as mock_gem_fb:
            with self.assertRaises(llm_gateway.RateLimitError):
                asyncio.run(
                    llm_gateway.invoke_agent_llm(
                        cloud_agent,
                        "system",
                        [{"sender_type": "user", "sender_name": "Sếp", "content": "hi"}],
                        tool_ctx=None,
                    )
                )
            mock_gem_fb.assert_not_awaited()

    def test_offline_mode_preserves_agent_local_ollama_model(self) -> None:
        db.update_settings({"offline_mode": True, "offline_model": "qwen2.5:3b"})
        local_coder = {
            "id": "coder",
            "name": "Kiên",
            "role": "coder",
            "role_title": "Coder",
            "provider": "ollama",
            "model": "qwen2.5-coder:7b",
            "fallback_provider": "gemini",
            "fallback_model": "gemini-3.5-flash-lite",
            "daily_token_limit": 100000,
            "daily_request_limit": 100,
            "allowed_tools": [],
        }
        fake_ok = llm_gateway.LLMResult(
            text="coder local ok",
            provider="ollama",
            model="qwen2.5-coder:7b",
            tokens_in=40,
            tokens_out=15,
            cost_usd=0.0,
        )
        with patch.object(llm_gateway, "_call_openai_compat", new=AsyncMock(return_value=fake_ok)) as mock_oai:
            res = asyncio.run(
                llm_gateway.invoke_agent_llm(
                    local_coder,
                    "system",
                    [{"sender_type": "user", "sender_name": "Sếp", "content": "code"}],
                    tool_ctx=None,
                )
            )
            self.assertEqual(res.model, "qwen2.5-coder:7b")
            self.assertEqual(mock_oai.await_args.args[2], "qwen2.5-coder:7b")

    def test_rag_embed_skips_gemini_in_offline_mode(self) -> None:
        db.update_settings({"offline_mode": True})
        fake_ollama_emb = ([b"\x00\x00\x80\x3f"], 1, "ollama/nomic-embed-text")
        with patch.object(rag_service, "get_env_value", return_value="fake-gemini-key"), \
             patch.object(rag_service, "_embed_via_gemini") as mock_gem, \
             patch.object(rag_service, "_embed_via_ollama", return_value=fake_ollama_emb) as mock_oll:
            blobs, dim, model_name = rag_service.embed_texts(["hello offline rag"])
            mock_gem.assert_not_called()
            mock_oll.assert_called_once()
            self.assertEqual(dim, 1)
            self.assertEqual(model_name, "ollama/nomic-embed-text")
            self.assertEqual(len(blobs), 1)

    def test_http_request_blocks_external_url_in_offline_mode(self) -> None:
        db.update_settings({"offline_mode": True})
        with self.assertRaises(ValueError) as ctx:
            asyncio.run(code_tools.safe_http_request("GET", "https://example.com"))
        self.assertIn("100% Offline", str(ctx.exception))

        # Non-app localhost port should still pass target validation in offline mode
        asyncio.run(code_tools._validate_http_target("http://localhost:11434/api/tags"))


if __name__ == "__main__":
    unittest.main()
