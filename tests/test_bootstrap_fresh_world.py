"""Real PostgreSQL checks for a deliberate brand-new world (no SQLite import)."""
import os
import unittest
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

os.environ.setdefault("BOT_TOKEN", "fresh-world-test-only")
from database.models.platform_identity import SharedWorldBinding
from scripts.bootstrap_fresh_world import (
    FRESH_WORLD_NO_SNAPSHOT, bootstrap_fresh_world,
)

TEST_URL = os.environ.get("PRESTOL_TEST_POSTGRES_URL") or os.environ.get("TEST_POSTGRES_URL")


@asynccontextmanager
async def temporary_database():
    """Create and drop a distinct database. NEVER run bootstrap on CI's main DB."""
    name = "prestol_fresh_test_" + uuid4().hex[:12]
    admin = create_async_engine(TEST_URL, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text('CREATE DATABASE "' + name + '"'))
        target = make_url(TEST_URL).set(database=name).render_as_string(
            hide_password=False
        )
        try:
            yield target
        finally:
            async with admin.connect() as conn:
                await conn.execute(text('DROP DATABASE IF EXISTS "' + name + '" WITH (FORCE)'))
    finally:
        await admin.dispose()


@unittest.skipUnless(TEST_URL, "Requires dedicated CI PostgreSQL with CREATE DATABASE privilege")
class FreshWorldTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_world_is_stamped_once_and_has_no_players(self):
        async with temporary_database() as url:
            world = await bootstrap_fresh_world(url)
            self.assertEqual(str(UUID(world)), world)
            engine = create_async_engine(url)
            try:
                async with engine.connect() as conn:
                    binding = (await conn.execute(
                        select(SharedWorldBinding.__table__)
                    )).mappings().one()
                    self.assertEqual(binding["world_id"], world)
                    self.assertEqual(binding["source_snapshot_sha256"], FRESH_WORLD_NO_SNAPSHOT)
                    self.assertEqual((await conn.execute(
                        text('SELECT count(*) FROM users')
                    )).scalar_one(), 0)
                    self.assertEqual((await conn.execute(
                        text('SELECT count(*) FROM gameplay_receipts')
                    )).scalar_one(), 0)
            finally:
                await engine.dispose()

            with self.assertRaisesRegex(RuntimeError, "BLOCKED"):
                await bootstrap_fresh_world(url)
            engine = create_async_engine(url)
            try:
                async with engine.connect() as conn:
                    self.assertEqual((await conn.execute(
                        select(SharedWorldBinding.world_id)
                    )).scalar_one(), world)
            finally:
                await engine.dispose()

    async def test_refuses_existing_objects_without_changing_them(self):
        async with temporary_database() as url:
            engine = create_async_engine(url)
            try:
                async with engine.begin() as conn:
                    await conn.execute(text("CREATE TABLE do_not_touch (id integer NOT NULL)"))
                    await conn.execute(text("INSERT INTO do_not_touch (id) VALUES (42)"))
                with self.assertRaisesRegex(RuntimeError, "BLOCKED"):
                    await bootstrap_fresh_world(url)
                async with engine.connect() as conn:
                    self.assertEqual((await conn.execute(
                        text("SELECT id FROM do_not_touch")
                    )).scalar_one(), 42)
                    found = (await conn.execute(text("""
                        SELECT count(*) FROM pg_catalog.pg_tables
                         WHERE schemaname='public' AND tablename='platform_world_binding'
                    """))).scalar_one()
                    self.assertEqual(found, 0)
            finally:
                await engine.dispose()

    async def test_refuses_legacy_sqlite_or_default_postgres_target(self):
        with self.assertRaises(ValueError):
            await bootstrap_fresh_world("sqlite+aiosqlite:///old.db")
        with self.assertRaises(ValueError):
            await bootstrap_fresh_world(
                "postgresql+asyncpg://u:p@127.0.0.1/postgres"
            )


if __name__ == "__main__":
    unittest.main()
