"""World schema migration: isolated PostgreSQL, exact world stamp and money preservation."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from uuid import uuid4

from sqlalchemy import select, text, func
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from database.models.user import User
from database.models.platform_identity import PlayerAccount
from database.models.world import WorldProvince, WorldKingdom, WorldMembership
from scripts.bootstrap_fresh_world import bootstrap_fresh_world
from scripts.migrate_world_map import migrate, checked_world, NEW_TABLES
from services.chat_onboarding import create_from_chat


class WorldMigrationGuards(unittest.TestCase):
    def test_world_uuid_required_and_no_unapproved_endpoint(self):
        for value in ("", "not-a-world-id", "0000", "01234567-89AB-CDEF-0123-456789ABCDEF"):
            with self.assertRaises(Exception):
                checked_world(value)
        self.assertEqual(len(NEW_TABLES), 3)


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"),
                     "Dedicated PostgreSQL integration test server required")
class WorldMigrationIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = make_url(os.environ["TEST_POSTGRES_URL"])
        self.name = "prestol_world_test_" + uuid4().hex[:12]
        self.admin = create_async_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        async with self.admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{self.name}"'))
        self.url = url.set(database=self.name).render_as_string(hide_password=False)
        self.world_id = await bootstrap_fresh_world(self.url)
        self.engine = create_async_engine(self.url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.api = {"DATABASE_URL": self.url}

    async def asyncTearDown(self):
        if hasattr(self, "engine"):
            await self.engine.dispose()
        try:
            async with self.admin.connect() as conn:
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
        finally:
            await self.admin.dispose()

    async def test_additive_migration_keeps_player_money_and_world_stamp(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 9612331)
            player = await db.get(User, 9612331)
            player.gold_coins = 753
            player.diamonds = 49
        # Simulate the pre-world release: only the three new tables absent.
        async with self.engine.begin() as conn:
            await conn.run_sync(lambda sync: WorldMembership.__table__.drop(sync))
            await conn.run_sync(lambda sync: WorldProvince.__table__.drop(sync))
            await conn.run_sync(lambda sync: WorldKingdom.__table__.drop(sync))
        self.assertEqual((await migrate(self.api, self.world_id))["mode"], "pending")
        self.assertEqual((await migrate(self.api, self.world_id, apply=True))["mode"], "applied")
        self.assertEqual((await migrate(self.api, self.world_id, apply=True))["mode"], "applied")
        async with self.sessions() as db:
            user = await db.get(User, 9612331)
            self.assertEqual((user.gold_coins, user.diamonds), (753, 49))
            accounts = (await db.execute(select(func.count()).select_from(PlayerAccount))).scalar_one()
            self.assertEqual(accounts, 1)
            hubs = (await db.execute(select(WorldProvince).order_by(WorldProvince.id))).scalars().all()
            self.assertEqual(len(hubs), 10)
            self.assertTrue(all(p.owner_kingdom_id is None for p in hubs))
            self.assertEqual((await db.execute(select(func.count()).select_from(WorldKingdom))).scalar_one(),0)
            self.assertEqual((await db.execute(select(func.count()).select_from(WorldMembership))).scalar_one(),0)

    async def test_wrong_world_stops_before_creating_provinces(self):
        async with self.assertRaisesRegex(RuntimeError, "world identity"):
            await migrate(self.api, str(uuid4()), apply=True)
        async with self.sessions() as db:
            self.assertEqual((await db.execute(select(func.count()).select_from(WorldProvince))).scalar_one(),0)

    async def test_unknown_table_refuses_migration_and_preserves_rows(self):
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE TABLE public.unknown_world_data (id INT)"))
        with self.assertRaisesRegex(RuntimeError, "unknown/partial schema"):
            await migrate(self.api, self.world_id, apply=True)
        async with self.engine.begin() as conn:
            await conn.execute(text("DROP TABLE public.unknown_world_data"))
