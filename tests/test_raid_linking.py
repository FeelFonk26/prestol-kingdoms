"""Raid targeting must respect linked TG identities of VK-first characters."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from unittest.mock import patch
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from core.config import settings
from database.models import user, base, army, market, battle, group, platform_identity
from handlers.battle import telegram_target
from services.battle_engine import player_report_name
from services.platform_accounts import resolve_account, ensure_character, issue_link, consume_link


class BattleIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_reply_attack_targets_linked_vk_first_character(self):
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "vk", 91234)
            internal = await ensure_character(db, account, "vk", 91234)
            token = await issue_link(db, "vk", 91234, "telegram")
            await consume_link(db, token, "telegram", 81234)
            with patch.object(settings, "ENABLE_PLATFORM_AUTH", True):
                target = await telegram_target(db, 81234)
            self.assertEqual(internal, -91234)
            self.assertEqual(target.telegram_id, -91234)

    async def test_legacy_telegram_target_remains_supported(self):
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=54321,
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            with patch.object(settings, "ENABLE_PLATFORM_AUTH", False):
                target = await telegram_target(db, 54321)
            self.assertEqual(target.telegram_id, 54321)

    def test_vk_character_never_gets_fake_telegram_link(self):
        vk = user.User(telegram_id=-123, full_name="VK [Hero] *Player*")
        tg = user.User(telegram_id=456, full_name="TG Hero")
        self.assertEqual(player_report_name(vk), "VK Hero Player")
        self.assertIn("tg://user?id=456", player_report_name(tg))
        self.assertNotIn("tg://", player_report_name(vk))
