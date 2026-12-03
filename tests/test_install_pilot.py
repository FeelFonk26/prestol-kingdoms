"""Test the pilot deploy parser without executing root commands or touching nginx."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.install_pilot import nginx_ssl_host, source_environment, ensure_vk_secret

SSL_SITE = """server {
    listen 80;
    server_name prestolkingdoms.duckdns.org;
    return 301 https://$host$request_uri;
}
server {
    listen 443 ssl;
    server_name prestolkingdoms.duckdns.org;
    ssl_certificate /etc/letsencrypt/live/prestolkingdoms.duckdns.org/fullchain.pem;
    location /api/health { proxy_pass http://127.0.0.1:8098; }
}
server {
    listen 443 ssl;
    server_name other.example.com;
}
"""


class PilotInstallerSafetyTests(unittest.TestCase):
    def test_selects_only_existing_https_prestol_vhost(self):
        idx = nginx_ssl_host(SSL_SITE, "prestolkingdoms.duckdns.org")
        changed = SSL_SITE[:idx] + "\n    include /etc/nginx/snippets/prestol-pilot.conf;\n" + SSL_SITE[idx:]
        self.assertIn("server_name prestolkingdoms.duckdns.org;\n    include /etc/nginx/snippets/prestol-pilot.conf;", changed)
        self.assertEqual(changed.count("include /etc/nginx/snippets/prestol-pilot.conf;"), 1)
        self.assertIn("proxy_pass http://127.0.0.1:8098;", changed)
        self.assertIn("server_name other.example.com;", changed)

    def test_refuses_missing_or_ambiguous_https_site(self):
        for config in (
            "server { listen 80; server_name prestolkingdoms.duckdns.org; }",
            SSL_SITE + SSL_SITE,
            'server { listen 443 ssl; server_name wrong.example.com; }',
            SSL_SITE.replace("listen 443 ssl;", "listen 80;")
                .replace("ssl_certificate /etc/letsencrypt/live/prestolkingdoms.duckdns.org/fullchain.pem;", ""),
        ):
            with self.subTest(config=config[:50]), self.assertRaises(RuntimeError):
                nginx_ssl_host(config, "prestolkingdoms.duckdns.org")

    def test_refuses_reinstall_to_existing_site(self):
        idx = nginx_ssl_host(SSL_SITE, "prestolkingdoms.duckdns.org")
        already = SSL_SITE[:idx] + "\n    include /etc/nginx/snippets/prestol-pilot.conf;\n" + SSL_SITE[idx:]
        with self.assertRaises(RuntimeError):
            nginx_ssl_host(already, "prestolkingdoms.duckdns.org")

    def test_only_selected_credentials_are_read(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(
                '# BOT_TOKEN=ignore\n'
                'DATABASE_URL=sqlite+aiosqlite:///prod.db\n'
                'BOT_TOKEN="test-token"\n'
                "VK_APP_SECRET='test-secret'\n"
                'VK_APP_ID=54935736\n'
            )
            fields = source_environment(path)
            self.assertEqual(fields, {
                "BOT_TOKEN": "test-token", "VK_APP_SECRET": "test-secret",
                "VK_APP_ID": "54935736",
            })
            self.assertNotIn("DATABASE_URL", fields)

    def test_hidden_vk_secret_is_only_requested_when_missing(self):
        already = {"VK_APP_SECRET": "alreadyConfigured123"}
        with patch("scripts.install_pilot.getpass.getpass") as ask:
            ensure_vk_secret(already)
            ask.assert_not_called()

        missing = {}
        with patch("scripts.install_pilot.sys.stdin.isatty", return_value=True), \
             patch("scripts.install_pilot.getpass.getpass",
                   return_value="protectedVKMIniAppKey1234") as ask:
            ensure_vk_secret(missing)
            ask.assert_called_once()
            self.assertEqual(missing["VK_APP_SECRET"], "protectedVKMIniAppKey1234")

    def test_non_interactive_or_invalid_vk_secret_stops_safely(self):
        with patch("scripts.install_pilot.sys.stdin.isatty", return_value=False), \
             patch("scripts.install_pilot.getpass.getpass") as ask:
            with self.assertRaisesRegex(RuntimeError, "interactive SSH"):
                ensure_vk_secret({})
            ask.assert_not_called()
        for value in ("", "too-short", "bad\nKEY", "not even a secret"):
            with self.subTest(value=value), \
                 patch("scripts.install_pilot.sys.stdin.isatty", return_value=True), \
                 patch("scripts.install_pilot.getpass.getpass", return_value=value):
                with self.assertRaisesRegex(RuntimeError, "format is invalid"):
                    ensure_vk_secret({})
