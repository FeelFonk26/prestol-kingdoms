import os
import unittest
from datetime import timedelta

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services.platform_accounts import resolve_account, issue_link, consume_link, claim_verified_auth, now_utc
from services.game_sessions import issue_session, authenticate_session, revoke_session
from sqlalchemy.exc import IntegrityError


class AccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_link_and_reuse(self):
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "telegram", 123)
            token = await issue_link(db, "telegram", 123, "vk")
            self.assertEqual(await consume_link(db, token, "vk", 456), account.id)
            self.assertEqual((await resolve_account(db, "vk", 456)).id, account.id)
            with self.assertRaises(ValueError):
                await consume_link(db, token, "vk", 789)

    async def test_conflict(self):
        async with self.sessions() as db, db.begin():
            await resolve_account(db, "vk", 456)
            token = await issue_link(db, "telegram", 123, "vk")
            with self.assertRaises(ValueError):
                await consume_link(db, token, "vk", 456)

    async def test_session(self):
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "telegram", 123)
            token = await issue_session(db, "telegram", 123)
            self.assertEqual((await authenticate_session(db, token)).account_id, account.id)
            await revoke_session(db, token)
            with self.assertRaises(ValueError):
                await authenticate_session(db, token)

    async def test_replay(self):
        expiry = now_utc()+timedelta(minutes=5)
        async with self.sessions() as db, db.begin():
            await claim_verified_auth(db, "telegram", "signature", expiry)
        async with self.sessions() as db, db.begin():
            await claim_verified_auth(db, "telegram", "signature", expiry)
            count = await db.execute(__import__("sqlalchemy").select(__import__("sqlalchemy").func.count()).select_from(platform_identity.AuthReplay))
            self.assertEqual(count.scalar_one(), 1)
        with self.assertRaises(ValueError):
            async with self.sessions() as db, db.begin():
                await claim_verified_auth(db, "telegram", "signature", now_utc()-timedelta(seconds=1))

    async def test_duplicate_target(self):
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "telegram", 123)
            first = await issue_link(db, "telegram", 123, "vk")
            second = await issue_link(db, "telegram", 123, "vk")
            await consume_link(db, first, "vk", 456)
            with self.assertRaises(ValueError):
                await issue_link(db, "telegram", 123, "vk")
            with self.assertRaises(ValueError):
                await consume_link(db, second, "vk", 789)
            self.assertEqual((await resolve_account(db, "vk", 456)).id, account.id)

    async def test_wrong_platform_and_expiry(self):
        from services.platform_accounts import digest
        async with self.sessions() as db, db.begin():
            token = await issue_link(db, "telegram", 123, "vk")
            with self.assertRaises(ValueError):
                await consume_link(db, token, "telegram", 789)
            challenge = await db.get(platform_identity.LinkChallenge, digest(token))
            challenge.expires_at = now_utc()-timedelta(seconds=1)
            await db.flush()
            with self.assertRaises(ValueError):
                await consume_link(db, token, "vk", 456)

    async def test_late_character_association(self):
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "telegram", 123)
            account_id = account.id
            self.assertIsNone(account.legacy_telegram_id)
            token = await issue_link(db, "telegram", 123, "vk")
            await consume_link(db, token, "vk", 456)
            db.add(user.User(telegram_id=123, gold_coins=4321))
            await db.flush()
            restored = await resolve_account(db, "telegram", 123)
            self.assertEqual(restored.id, account_id)
            self.assertEqual(restored.legacy_telegram_id, 123)
            self.assertEqual((await resolve_account(db, "vk", 456)).id, account_id)
            self.assertEqual((await db.get(user.User, 123)).gold_coins, 4321)

    async def test_shared_character_both_directions(self):
        from services.platform_accounts import ensure_character
        from database.crud.user_crud import get_user
        for source, target, uid, other in (("telegram", "vk", 1001, 2001), ("vk", "telegram", 2002, 1002)):
            async with self.sessions() as db, db.begin():
                account = await resolve_account(db, source, uid)
                key = await ensure_character(db, account, source, uid)
                player = await get_user(db, key)
                player.gold_coins = 4321
                await db.flush()
                token = await issue_link(db, source, uid, target)
                self.assertEqual(await consume_link(db, token, target, other), account.id)
                linked = await resolve_account(db, target, other)
                self.assertEqual(await ensure_character(db, linked, target, other), key)
                self.assertEqual((await get_user(db, key)).gold_coins, 4321)
                self.assertEqual((await get_user(db, key)).army.infantry_count, 10)
                self.assertEqual((await get_user(db, key)).base.hq_level, 1)
