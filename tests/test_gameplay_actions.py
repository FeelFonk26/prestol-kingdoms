import os
import unittest
from uuid import uuid4
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services.platform_accounts import resolve_account
from services.gameplay_actions import execute_action

class GameplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=123, gold_coins=1000,
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            self.account = (await resolve_account(db, "telegram", 123)).id

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_training_and_replay(self):
        body = {"request_id": str(uuid4()), "action": "train_troops", "troop_type": "infantry", "amount": 5}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertEqual(first["gold"], 900)
            self.assertEqual(first["troops"], 20)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), first)
            with self.assertRaises(ValueError):
                await execute_action(db, self.account, dict(body, amount=6))
            self.assertEqual((await db.get(user.User, 123)).gold_coins, 900)

    async def test_insufficient_funds(self):
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, {"request_id": str(uuid4()), "action": "upgrade_hq"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["gold"], 1000)

    async def test_invalid_quantity(self):
        async with self.sessions() as db, db.begin():
            for amount in (True, -1, 0, 1001, 1.5):
                with self.assertRaises(ValueError):
                    await execute_action(db, self.account, {"request_id": str(uuid4()), "action": "train_troops", "troop_type": "infantry", "amount": amount})

    async def test_daily_reward_once_for_both_duplicate_and_new_requests(self):
        first_action = {"request_id": str(uuid4()), "action": "claim_daily"}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, first_action)
            self.assertTrue(first["ok"])
            self.assertEqual(first["gold"], 1500)
            diamonds = first["diamonds"]
        async with self.sessions() as db, db.begin():
            replay = await execute_action(db, self.account, first_action)
            self.assertEqual(replay, first)
            another = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "claim_daily"})
            self.assertFalse(another["ok"])
            self.assertEqual(another["gold"], 1500)
            self.assertEqual(another["diamonds"], diamonds)

    async def test_vip_is_atomic_and_request_identity_protects_membership(self):
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, 123)
            player.diamonds = 450
        body = {"request_id": str(uuid4()), "action": "buy_vip", "plan_key": "7d"}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertEqual(first["diamonds"], 150)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), first)
            with self.assertRaises(ValueError):
                await execute_action(db, self.account, dict(body, plan_key="2d"))
            player = await db.get(user.User, 123)
            self.assertEqual(player.membership_tier, "VIP")
            self.assertIsNotNone(player.membership_expires_at)
            rejected = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "buy_vip", "plan_key": "28d"})
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["diamonds"], 150)

    async def test_vip_rejects_unrecognized_plans(self):
        for plan in (None, "", "300d", 2, "VIP", True):
            with self.subTest(plan=plan):
                async with self.sessions() as db, db.begin():
                    with self.assertRaises(ValueError):
                        await execute_action(db, self.account, {
                            "request_id": str(uuid4()), "action": "buy_vip",
                            "plan_key": plan})
