"""Test the pilot deploy parser without executing root commands or touching nginx."""
import tempfile
import unittest
from pathlib import Path

from scripts.install_pilot import nginx_ssl_host, source_environment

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
