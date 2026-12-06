"""Destructive-test-safe PostgreSQL marketplace concurrency tests.

Requires PRESTOL_TEST_POSTGRES_URL pointing to a disposable PostgreSQL database.
Each run uses a unique temporary schema and never touches public/game tables.
"""
import asyncio
import os
import unittest
from uuid import uuid4

os.environ.setdefault("BOT_TOKEN", "test-token")
from sqlalchemy import text, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from database.crud.market_crud import (
    create_market_listing, buy_market_item, cancel_market_listing,
)
from services.inventory import grant_item


@unittest.skipUnless(os.getenv("PRESTOL_TEST_POSTGRES_URL"),
                     "Requires isolated PRESTOL_TEST_POSTGRES_URL")
class PostgreSQLMarketplaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["PRESTOL_TEST_POSTGRES_URL"]
        if not url.startswith("postgresql+asyncpg://"):
            self.fail("PostgreSQL+asyncpg required")
        self.schema = "prestol_market_test_" + uuid4().hex
        self.admin = create_async_engine(url, pool_pre_ping=True)
        async with self.admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        # Every pooled connection is pinned to this unique test schema.
        self.engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": self.schema}},
            pool_pre_ping=True)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            db.add_all([
                user.User(telegram_id=101, full_name="Seller", gold_coins=100),
                user.User(telegram_id=102, full_name="Buyer A", gold_coins=100),
                user.User(telegram_id=103, full_name="Buyer B", gold_coins=100),
            ])
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        async with self.admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.admin.dispose()

    async def _offer(self):
        async with self.sessions() as db:
            seller = await db.get(user.User, 101)
            await grant_item(db, seller, "SHIELD", "pg-test-shield")
            await db.commit()
            ok, message = await create_market_listing(db, seller, "SHIELD", "GOLD", 40)
            self.assertTrue(ok, message)
            return (await db.execute(select(market.MarketItem.id))).scalar_one()

    async def test_two_buyers_only_one_can_settle(self):
        listing_id = await self._offer()

        async def buy(uid):
            async with self.sessions() as db:
                buyer = await db.get(user.User, uid)
                return await buy_market_item(db, buyer, listing_id)

        results = await asyncio.wait_for(asyncio.gather(buy(102), buy(103)), timeout=20)
        self.assertEqual(sum(ok for ok, _ in results), 1, results)
        async with self.sessions() as db:
            players = [await db.get(user.User, uid) for uid in (101, 102, 103)]
            self.assertEqual([p.gold_coins for p in players][0], 140)
            self.assertEqual(sum(p.gold_coins for p in players), 300)
            owned = (await db.execute(select(market.OwnedItem))).scalars().all()
            self.assertEqual(len(owned), 1)
            self.assertIn(owned[0].owner_id, (102, 103))
            self.assertFalse((await db.get(market.MarketItem, listing_id)).is_active)
            self.assertEqual((await db.execute(select(market.MarketEscrow))).scalars().all(), [])

    async def test_only_one_listing_can_reserve_a_owned_item(self):
        async with self.sessions() as db:
            seller = await db.get(user.User, 101)
            await grant_item(db, seller, "SHIELD", "pg-test-shield")
            await db.commit()

        async def list_item():
            async with self.sessions() as db:
                seller = await db.get(user.User, 101)
                return await create_market_listing(db, seller, "SHIELD", "GOLD", 40)

        results = await asyncio.wait_for(
            asyncio.gather(list_item(), list_item()), timeout=20)
        self.assertEqual(sum(ok for ok, _ in results), 1, results)
        async with self.sessions() as db:
            self.assertEqual(len((await db.execute(select(market.MarketItem))).scalars().all()), 1)
            self.assertEqual(len((await db.execute(select(market.MarketEscrow))).scalars().all()), 1)
            self.assertEqual(len((await db.execute(select(market.OwnedItem))).scalars().all()), 1)

    async def test_replayed_purchase_cannot_charge_or_transfer_again(self):
        listing_id = await self._offer()
        for expected in (True, False):
            async with self.sessions() as db:
                buyer = await db.get(user.User, 102)
                ok, message = await buy_market_item(db, buyer, listing_id)
                self.assertEqual(ok, expected, message)
        async with self.sessions() as db:
            seller = await db.get(user.User, 101)
            buyer = await db.get(user.User, 102)
            self.assertEqual((seller.gold_coins, buyer.gold_coins), (140, 60))
            item = (await db.execute(select(market.OwnedItem))).scalar_one()
            self.assertEqual(item.owner_id, 102)
            self.assertEqual((await db.execute(select(market.MarketEscrow))).scalars().all(), [])

    async def test_stale_escrow_owner_rejected_without_charging(self):
        listing_id = await self._offer()
        async with self.sessions() as db:
            escrow = await db.get(market.MarketEscrow, listing_id)
            owned = await db.get(market.OwnedItem, escrow.item_id)
            owned.owner_id = 103
            await db.commit()
        async with self.sessions() as db:
            buyer = await db.get(user.User, 102)
            ok, message = await buy_market_item(db, buyer, listing_id)
            self.assertFalse(ok, message)
        async with self.sessions() as db:
            self.assertEqual((await db.get(user.User, 101)).gold_coins, 100)
            self.assertEqual((await db.get(user.User, 102)).gold_coins, 100)
            self.assertTrue((await db.get(market.MarketItem, listing_id)).is_active)

    async def test_insufficient_funds_keeps_listing_and_escrow(self):
        listing_id = await self._offer()
        async with self.sessions() as db:
            buyer = await db.get(user.User, 102)
            buyer.gold_coins = 0
            await db.commit()
        async with self.sessions() as db:
            buyer = await db.get(user.User, 102)
            ok, message = await buy_market_item(db, buyer, listing_id)
            self.assertFalse(ok, message)
        async with self.sessions() as db:
            listing = await db.get(market.MarketItem, listing_id)
            escrow = await db.get(market.MarketEscrow, listing_id)
            self.assertTrue(listing.is_active)
            self.assertIsNotNone(escrow)
            self.assertEqual((await db.get(market.OwnedItem, escrow.item_id)).owner_id, 101)
            self.assertEqual((await db.get(user.User, 101)).gold_coins, 100)

    async def test_seller_cannot_buy_own_listing(self):
        listing_id = await self._offer()
        async with self.sessions() as db:
            seller = await db.get(user.User, 101)
            ok, message = await buy_market_item(db, seller, listing_id)
            self.assertFalse(ok, message)
        async with self.sessions() as db:
            self.assertTrue((await db.get(market.MarketItem, listing_id)).is_active)
            self.assertIsNotNone(await db.get(market.MarketEscrow, listing_id))

    async def test_cancel_racing_buy_preserves_one_item(self):
        listing_id = await self._offer()

        async def cancel():
            async with self.sessions() as db:
                seller = await db.get(user.User, 101)
                return await cancel_market_listing(db, seller, listing_id)

        async def buy():
            async with self.sessions() as db:
                buyer = await db.get(user.User, 102)
                return await buy_market_item(db, buyer, listing_id)

        results = await asyncio.wait_for(asyncio.gather(cancel(), buy()), timeout=20)
        self.assertEqual(sum(ok for ok, _ in results), 1, results)
        async with self.sessions() as db:
            item = (await db.execute(select(market.OwnedItem))).scalar_one()
            seller = await db.get(user.User, 101)
            buyer = await db.get(user.User, 102)
            self.assertEqual(seller.gold_coins + buyer.gold_coins, 200)
            self.assertEqual((seller.gold_coins, buyer.gold_coins),
                             (140, 60) if item.owner_id == 102 else (100, 100))
            self.assertEqual((await db.execute(select(market.MarketEscrow))).scalars().all(), [])
