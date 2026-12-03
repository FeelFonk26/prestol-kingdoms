import asyncio
import os
import unittest
from uuid import uuid4
os.environ.setdefault("BOT_TOKEN", "test-token")
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services.platform_accounts import resolve_account
from services.gameplay_actions import execute_action

@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"), "Dedicated PostgreSQL test database required")
class ConcurrentGameplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(os.environ["TEST_POSTGRES_URL"])
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.uid = uuid4().int % (2**62) + 1
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=self.uid, gold_coins=1000,
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            self.account = (await resolve_account(db, "telegram", self.uid)).id

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def purchase(self, request_id):
        async with self.sessions() as db, db.begin():
            return await execute_action(db, self.account, {
                "request_id": request_id, "action": "train_troops",
                "troop_type": "infantry", "amount": 40})

    async def test_parallel_spending(self):
        results = await asyncio.wait_for(asyncio.gather(
            self.purchase(str(uuid4())), self.purchase(str(uuid4()))), timeout=15)
        self.assertEqual(sum(r["ok"] for r in results), 1)
        async with self.sessions() as db:
            self.assertEqual((await db.get(user.User, self.uid)).gold_coins, 200)

    async def test_parallel_replay(self):
        key = str(uuid4())
        a, b = await asyncio.wait_for(asyncio.gather(
            self.purchase(key), self.purchase(key)), timeout=15)
        self.assertTrue(a["ok"])
        self.assertEqual(a, b)
        async with self.sessions() as db:
            self.assertEqual((await db.get(user.User, self.uid)).gold_coins, 200)

    async def daily(self, request_id):
        async with self.sessions() as db, db.begin():
            return await execute_action(db, self.account, {
                "request_id": request_id, "action": "claim_daily"})

    async def test_parallel_daily_requests_only_grant_once(self):
        one, two = await asyncio.wait_for(asyncio.gather(
            self.daily(str(uuid4())), self.daily(str(uuid4()))), timeout=15)
        self.assertEqual(sum(x["ok"] for x in (one, two)), 1)
        self.assertEqual(sorted(x["gold"] for x in (one, two)), [1500, 1500])
        async with self.sessions() as db:
            current = await db.get(user.User, self.uid)
            self.assertEqual(current.gold_coins, 1500)

    async def test_parallel_vip_purchases_do_not_overspend(self):
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, self.uid)
            player.diamonds = 1100

        async def purchase_vip(request_id):
            async with self.sessions() as db, db.begin():
                return await execute_action(db, self.account, {
                    "request_id": request_id, "action": "buy_vip",
                    "plan_key": "28d"})

        one, two = await asyncio.wait_for(asyncio.gather(
            purchase_vip(str(uuid4())), purchase_vip(str(uuid4()))), timeout=15)
        self.assertEqual(sum(x["ok"] for x in (one, two)), 1)
        async with self.sessions() as db:
            player = await db.get(user.User, self.uid)
            self.assertEqual(player.diamonds, 100)
            self.assertEqual(player.membership_tier, "VIP")
            self.assertIsNotNone(player.membership_expires_at)

    async def test_opposing_raids_use_stable_locks_and_conserve_gold(self):
        from sqlalchemy import select, func
        from database.models.battle import BattleLog
        target_uid = uuid4().int % (2**62) + 1
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=target_uid, gold_coins=1000,
                             army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            target_id = (await resolve_account(db, "telegram", target_uid)).id
        async def raid(attacker_id, defender_id):
            async with self.sessions() as db, db.begin():
                return await execute_action(db, attacker_id, {
                    "request_id": str(uuid4()), "action": "raid",
                    "target_account_id": defender_id
                })
        one, two = await asyncio.wait_for(asyncio.gather(
            raid(self.account, target_id), raid(target_id, self.account)), timeout=15)
        self.assertTrue(one["ok"])
        self.assertTrue(two["ok"])
        self.assertFalse(one["victory"])
        self.assertFalse(two["victory"])
        async with self.sessions() as db:
            first = await db.get(user.User, self.uid)
            second = await db.get(user.User, target_uid)
            self.assertEqual(first.gold_coins + second.gold_coins, 2000)
            self.assertEqual((first.raid_horns, second.raid_horns), (2, 2))
            battles = (await db.execute(select(func.count()).select_from(BattleLog)
                      .where(BattleLog.attacker_id.in_([self.uid, target_uid])))).scalar_one()
            self.assertEqual(battles, 2)
