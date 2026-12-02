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
