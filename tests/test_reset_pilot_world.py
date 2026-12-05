"""Destructive-reset regression tests run ONLY against an isolated, random test DB.

Never run reset against TEST_POSTGRES_URL itself. Each test bootstraps a new
throwaway database and destroys only that test database in cleanup.
"""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database.models import user, base, army, group, market, battle, platform_identity
from services.platform_accounts import digest, now_utc
from services.chat_onboarding import (
    create_from_chat, entry_state, issue_link_from_chat, stage_link_from_chat,
    confirm_staged_link_from_chat, approve_link_from_source, profile_from_chat,
)
from scripts.bootstrap_fresh_world import bootstrap_fresh_world
from scripts.reset_pilot_world import (
    expected_tables, inspect_world, validate_expected_world, validate_database_target,
)


class ResetGuardTests(unittest.TestCase):
    def test_bad_ids_and_db_locations_are_refused(self):
        for value in ("", "test-world", "000", "7A0C6E47-9F3E-4EE6-AFB8-2F5EF9FD1639"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_expected_world(value)
        for url in (
            "sqlite+aiosqlite:///:memory:",
            "postgresql+asyncpg://x:y@remote.example.com/prestol",
            "postgresql+asyncpg://x:y@127.0.0.1/postgres",
            "postgresql+asyncpg://x:y@127.0.0.1/template1",
        ):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                validate_database_target(url)

    def test_world_stamp_cannot_be_truncated(self):
        self.assertIn("users", expected_tables())
        self.assertIn("player_accounts", expected_tables())
        self.assertIn("platform_registration_drafts", expected_tables())
        self.assertIn("platform_auth_replays", expected_tables())
        self.assertIn("game_sessions", expected_tables())
        self.assertIn("gameplay_receipts", expected_tables())
        self.assertIn("daily_streak_state", expected_tables())
        self.assertIn("fortune_wheel_state", expected_tables())
        self.assertNotIn("platform_world_binding", expected_tables())


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"),
                     "Dedicated PostgreSQL integration test server required")
class ResetIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = make_url(os.environ["TEST_POSTGRES_URL"])
        self.name = "prestol_reset_test_" + uuid4().hex[:12]
        self.admin_url = url.set(database="postgres")
        self.world_url = url.set(database=self.name).render_as_string(hide_password=False)
        self.admin = create_async_engine(self.admin_url, isolation_level="AUTOCOMMIT")
        async with self.admin.connect() as db:
            await db.execute(text(f'CREATE DATABASE "{self.name}"'))
        self.world_id = await bootstrap_fresh_world(self.world_url)
        self.engine = create_async_engine(self.world_url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.api = {"DATABASE_URL": self.world_url}

    async def asyncTearDown(self):
        if hasattr(self, "engine"):
            await self.engine.dispose()
        try:
            async with self.admin.connect() as db:
                await db.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
        finally:
            await self.admin.dispose()

    async def seed_accounts(self):
        async with self.sessions() as db, db.begin():
            tg = await create_from_chat(db, "telegram", 1234561)
            vk = await create_from_chat(db, "vk", 2345672)
            token, target = await issue_link_from_chat(db, "telegram", 1234561)
            self.assertEqual(target, "vk")
            db.add(platform_identity.ChatLinkPending(
                platform="vk", external_id=3456783, token_hash=digest(token),
                expires_at=now_utc()+timedelta(minutes=5)))
            db.add(platform_identity.RegistrationDraft(
                platform="vk", external_id=7654321, name="New",
                reference="f"*24, expires_at=now_utc()+timedelta(minutes=5)))
            db.add(platform_identity.GameSession(
                token_hash=digest("example-token"), account_id=tg.account_id,
                platform="telegram", expires_at=now_utc()+timedelta(hours=1)))
            db.add(platform_identity.AuthReplay(
                fingerprint=digest("old-signed-login"),
                expires_at=now_utc()+timedelta(minutes=5)))
            db.add(platform_identity.GameplayReceipt(
                account_id=tg.account_id, request_id=str(uuid4()),
                payload_hash="a"*64, response_json='{"ok":true}', created_at=now_utc()))
            db.add(platform_identity.FortuneWheelState(
                account_id=tg.account_id, last_free_spin_at=now_utc()))
            db.add(platform_identity.DailyStreakState(
                account_id=tg.account_id, next_day=4))
            db.add(group.GroupSettings(chat_id=-111222, title="ПРЕСТОЛ тест"))
            db.add(battle.BattleLog(attacker_id=1234561, defender_id=-2345672,
                winner_id=1234561, loot_gold=10, loot_diamonds=0,
                attacker_losses=0, wall_damage=1, summary="test"))
            owned = market.OwnedItem(id=str(uuid4()), owner_id=1234561,
                    item_type="SHIELD", grant_key="reset-test-item")
            listing = market.MarketItem(
                seller_id=1234561, item_name="Shield", item_type="SHIELD",
                quantity=1, currency="GOLD", price=100, is_active=True)
            db.add_all((owned, listing))
            await db.flush()
            db.add(market.MarketEscrow(listing_id=listing.id, item_id=owned.id))
        return tg, vk

    async def test_complete_reset_preserves_world_and_allows_fresh_link(self):
        await self.seed_accounts()
        await self.engine.dispose()  # close pooled test DB clients before exclusivity guard
        before = await inspect_world(self.api, self.world_id)
        self.assertGreater(before["users"], 0)
        self.assertGreater(before["game_sessions"], 0)
        self.assertGreater(before["gameplay_receipts"], 0)
        self.assertGreater(before["market_escrow"], 0)
        self.assertGreater(before["chat_link_pending"], 0)
        deleted = await inspect_world(self.api, self.world_id,
                                      apply=True, expected_counts=before)
        self.assertEqual(deleted, before)
        self.assertFalse(any((await inspect_world(self.api, self.world_id)).values()))
        async with self.engine.connect() as db:
            rows = (await db.execute(text(
                "SELECT world_id, source_snapshot_sha256 FROM public.platform_world_binding"
            ))).one()
            self.assertEqual(rows[0], self.world_id)
            self.assertEqual(rows[1], "0"*64)
        async with self.sessions() as db, db.begin():
            self.assertEqual((await entry_state(db,"telegram",1234561)).status, "new")
            self.assertEqual((await entry_state(db,"vk",2345672)).status, "new")
            await create_from_chat(db, "telegram", 1234561)
            code, target = await issue_link_from_chat(db, "telegram", 1234561)
            staged = await stage_link_from_chat(db, code, "vk", 2345672)
            await confirm_staged_link_from_chat(db,"vk",2345672,staged.request_ref)
            await approve_link_from_source(db,"telegram",1234561,2345672,
                                           staged.request_ref)
            one = await profile_from_chat(db,"telegram",1234561)
            other = await profile_from_chat(db,"vk",2345672)
            self.assertEqual(one, other)
            self.assertTrue(one.telegram_connected and one.vk_connected)

    async def test_wrong_stamp_or_changed_counts_never_clear_rows(self):
        await self.seed_accounts()
        await self.engine.dispose()  # release seed DB connection before exclusive audit
        before = await inspect_world(self.api, self.world_id)
        with self.assertRaisesRegex(RuntimeError, "wrong world"):
            await inspect_world(self.api, str(uuid4()), apply=True)
        changed = dict(before)
        changed["users"] = before["users"] + 1
        with self.assertRaisesRegex(RuntimeError, "changed since"):
            await inspect_world(self.api, self.world_id,
                                apply=True, expected_counts=changed)
        self.assertEqual(await inspect_world(self.api, self.world_id), before)

    async def test_unknown_table_or_other_connection_blocks_reset(self):
        await self.seed_accounts()
        await self.engine.dispose()  # release seed DB connection before exclusive audit
        before = await inspect_world(self.api, self.world_id)
        async with self.engine.begin() as db:
            await db.execute(text("CREATE TABLE public.unreviewed_data (id int)"))
        await self.engine.dispose()
        with self.assertRaisesRegex(RuntimeError, "tables differ"):
            await inspect_world(self.api, self.world_id, apply=True)
        async with self.engine.begin() as db:
            await db.execute(text("DROP TABLE public.unreviewed_data"))
        await self.engine.dispose()
        async with self.engine.connect() as outsider:
            await outsider.execute(text("SELECT 1"))
            with self.assertRaisesRegex(RuntimeError, "concurrent PostgreSQL"):
                await inspect_world(self.api, self.world_id, apply=True)
        await self.engine.dispose()
        self.assertEqual(await inspect_world(self.api, self.world_id), before)
