import os
import unittest

os.environ.setdefault("BOT_TOKEN", "cutover-test-token")

from scripts.promote_staged_world import close_brace, replace_server_health


HEALTH = """location = /api/health {
    proxy_pass http://127.0.0.1:8099;
}"""


class NginxStagedCutoverTests(unittest.TestCase):
    def test_keeps_other_nginx_vhosts_untouched(self):
        old = """
server {
    listen 443 ssl;
    server_name other.example;
    location / { return 200; }
}
server {
    listen 80;
    server_name prestolkingdoms.duckdns.org;
    location / { return 301 https://$host$request_uri; }
}
server {
    listen 443 ssl;
    server_name prestolkingdoms.duckdns.org;
    include /etc/nginx/snippets/prestol-pilot.conf;
    location /api/ { proxy_pass http://127.0.0.1:8020; }
}
"""
        updated = replace_server_health(old, HEALTH)
        self.assertIsNotNone(updated)
        self.assertEqual(updated.count("location = /api/health"), 1)
        self.assertIn("location /api/ { proxy_pass http://127.0.0.1:8020; }", updated)
        self.assertIn("server_name other.example;", updated)
        self.assertIn("location / { return 301 https://$host$request_uri; }", updated)

    def test_replaces_existing_exact_health_location(self):
        old = """
server {
    listen 443 ssl;
    server_name prestolkingdoms.duckdns.org;
    include /etc/nginx/snippets/prestol-pilot.conf;
    location = /api/health {
        proxy_pass http://127.0.0.1:8080;
    }
}
"""
        updated = replace_server_health(old, HEALTH)
        self.assertEqual(updated.count("location = /api/health"), 1)
        self.assertNotIn("127.0.0.1:8080", updated)
        self.assertIn("127.0.0.1:8099", updated)

    def test_refuses_ambiguous_ssl_sites(self):
        block = """
server {
    listen 443 ssl;
    server_name prestolkingdoms.duckdns.org;
    include /etc/nginx/snippets/prestol-pilot.conf;
}
"""
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            replace_server_health(block + block, HEALTH)

    def test_refuses_missing_original_pilot_snippet(self):
        text = """
server {
    listen 443 ssl;
    server_name prestolkingdoms.duckdns.org;
}
"""
        with self.assertRaisesRegex(RuntimeError, "pilot include"):
            replace_server_health(text, HEALTH)

    def test_no_match_does_not_change_unrelated_site(self):
        self.assertIsNone(replace_server_health(
            "server { listen 443 ssl; server_name other.example; }\n", HEALTH
        ))

    def test_close_brace_balanced(self):
        text = "server { location / { return 200; } } trailing"
        self.assertEqual(text[close_brace(text, text.index("{")):], " trailing")


if __name__ == "__main__":
    unittest.main()
