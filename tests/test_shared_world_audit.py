"""Preflight for physical single PostgreSQL before activating four clients."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import tempfile
import unittest
from pathlib import Path
from scripts.audit_shared_world import audit_pair, normalized_database_target, read_environment


def env(url, *, world="931ebff8-46bb-455d-8ac5-4c5ca9a76802", role="bot"):
    return {
        "DATABASE_URL": url,
        "ENABLE_PLATFORM_AUTH": "true",
        "ENVIRONMENT": "production",
        "EXPECTED_WORLD_ID": world,
        "BOT_ONLY": "true" if role == "bot" else "false",
        "API_ONLY": "false" if role == "bot" else "true",
        "PORT": "0" if role == "bot" else "8099",
        "API_BIND_HOST": "127.0.0.1",
    }


class SharedWorldAuditTests(unittest.TestCase):
    DB = "postgresql+asyncpg://bot:secret@127.0.0.1:5432/prestol_shared"
    API = "postgresql+asyncpg://api:othersecret@127.0.0.1:5432/prestol_shared"

    def test_same_database_different_roles_allowed(self):
        identity, target = audit_pair(env(self.DB), env(self.API, role="api"))
        self.assertEqual(target, ("127.0.0.1", 5432, "prestol_shared"))
        self.assertEqual(len(identity), 36)

    def test_different_database_or_world_is_fatal(self):
        tests = (
            env(self.API.replace("prestol_shared", "old_pilot"), role="api"),
            env(self.API, role="api", world="4b3b53cf-78f0-4f4a-b052-c35189a8d8dd"),
            {**env(self.API, role="api"), "API_ONLY": "false"},
            {**env(self.API, role="api"), "API_BIND_HOST": "0.0.0.0"},
        )
        for wrong in tests:
            with self.subTest(wrong={key: value for key, value in wrong.items()
                                    if key not in ("DATABASE_URL",)}), self.assertRaises(ValueError):
                audit_pair(env(self.DB), wrong)

    def test_development_or_dual_pollers_refused(self):
        for wrong in (
            {**env(self.DB), "ENVIRONMENT": "development"},
            {**env(self.DB), "BOT_ONLY": "false"},
            {**env(self.DB), "PORT": "8099"},
            {**env(self.DB), "API_ONLY": "true"},
        ):
            with self.assertRaises(ValueError):
                audit_pair(wrong, env(self.API, role="api"))

    def test_invalid_url_and_duplicate_env_keys_rejected(self):
        with self.assertRaises(ValueError):
            normalized_database_target("sqlite+aiosqlite:///game.db")
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "service.env"
            p.write_text("PORT=8099\nPORT=5555\n")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                read_environment(p)
