import unittest
from pathlib import Path
from unittest.mock import patch

from backend import security


class LanNetworkSecurityTestCase(unittest.TestCase):
    def test_default_host_guard_blocks_lan_and_public_hosts(self) -> None:
        with patch("backend.security.get_env_value", return_value=""):
            self.assertTrue(security.is_allowed_host("localhost:8899"))
            self.assertTrue(security.is_allowed_host("127.0.0.1:8899"))
            self.assertFalse(security.is_allowed_host("192.168.1.50:8080"))
            self.assertFalse(security.is_allowed_host("team-ai.lan:8080"))
            self.assertFalse(security.is_allowed_host("evil.example.com"))

    def test_explicit_allowed_hosts_enables_lan_proxy_while_blocking_wildcards_and_evil(self) -> None:
        def _fake_env(key: str, default: str = "") -> str:
            if key == "ALLOWED_HOSTS":
                return "192.168.1.50, team-ai.lan:8080, *, bad/host, user@10.0.0.1"
            if key == "ALLOWED_ORIGINS":
                return "http://192.168.1.50:8080, http://team-ai.lan:8080"
            return default

        with patch("backend.security.get_env_value", side_effect=_fake_env):
            self.assertTrue(security.is_allowed_host("192.168.1.50:8080"))
            self.assertTrue(security.is_allowed_host("team-ai.lan:8080"))
            self.assertTrue(security.is_allowed_origin("http://192.168.1.50:8080"))
            self.assertTrue(security.is_allowed_origin("http://team-ai.lan:8080"))
            # Wildcard, malformed entries, and unapproved domains MUST remain blocked
            self.assertFalse(security.is_allowed_host("evil.example.com"))
            self.assertFalse(security.is_allowed_host("10.0.0.1"))
            self.assertFalse(security.is_allowed_host("localhost#evil.com"))
            self.assertFalse(security.is_allowed_host("localhost?x=1"))
            self.assertFalse(security.is_allowed_origin("https://evil.example.com"))

    def test_default_ports_80_and_443_are_normalized_in_origin_check(self) -> None:
        def _fake_env(key: str, default: str = "") -> str:
            if key == "ALLOWED_ORIGINS":
                return "http://10.10.0.25:80, https://team-ai.lan:443"
            if key == "PUBLIC_APP_PORT":
                return "80"
            return default

        with patch("backend.security.get_env_value", side_effect=_fake_env):
            self.assertTrue(security.is_allowed_origin("http://10.10.0.25"))
            self.assertTrue(security.is_allowed_origin("http://10.10.0.25:80"))
            self.assertTrue(security.is_allowed_origin("https://team-ai.lan"))
            self.assertTrue(security.is_allowed_origin("http://localhost"))

    def test_lan_compose_enforces_internal_airgap_network_and_nginx_proxy(self) -> None:
        root = Path(__file__).resolve().parent.parent.parent
        compose_path = root / "docker-compose.lan.yml"
        nginx_path = root / "deploy" / "nginx" / "team-ai-lan.conf"
        self.assertTrue(compose_path.exists())
        self.assertTrue(nginx_path.exists())

        compose_text = compose_path.read_text(encoding="utf-8")
        self.assertIn("internal: true", compose_text)
        self.assertIn("ai_airgap", compose_text)
        self.assertIn("nginx-proxy:", compose_text)
        self.assertIn("ALLOWED_HOSTS:", compose_text)

        nginx_text = nginx_path.read_text(encoding="utf-8")
        self.assertIn("proxy_set_header Upgrade $http_upgrade;", nginx_text)
        self.assertIn("proxy_read_timeout 240s;", nginx_text)
        self.assertIn("location = /ws/terminal", nginx_text)
        self.assertIn("deny all;", nginx_text)


if __name__ == "__main__":
    unittest.main()
