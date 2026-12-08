"""Marketplace safety regression tests; run without a live PostgreSQL server."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy import select
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from database.crud.market_crud import (
    create_market_listing, buy_market_item, cancel_market_listing,
    get_active_listings,
)
from services.inventory import grant_item, inventory_summary


class MarketplaceSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db:
            db.add_all([user.User(telegram_id=11, full_name="Seller", gold_coins=100),
                        user.User(telegram_id=12, full_name="Buyer", gold_coins=100)])
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_sqlite_market_writes_fail_closed_without_moving_assets(self):
        async with self.sessions() as db:
            seller = await db.get(user.User, 11)
            buyer = await db.get(user.User, 12)
            item_id = await grant_item(db, seller, "SHIELD", "grant:shield:11")
            await db.commit()
            self.assertEqual((await create_market_listing(
                db, seller, "SHIELD", "GOLD", 50))[0], False)
            self.assertEqual((await buy_market_item(db, buyer, 1))[0], False)
            self.assertEqual((await cancel_market_listing(db, seller, 1))[0], False)
            self.assertEqual((await inventory_summary(db, 11)),
                             [{"type": "SHIELD", "available": 1, "reserved": 0}])
            self.assertEqual((await db.get(market.OwnedItem, item_id)).owner_id, 11)
            self.assertEqual((await db.get(user.User, 11)).gold_coins, 100)
            self.assertEqual((await db.get(user.User, 12)).gold_coins, 100)
            self.assertEqual((await db.execute(select(market.MarketItem))).scalars().all(), [])

    async def test_legacy_listing_without_escrow_is_not_visible(self):
        async with self.sessions() as db:
            db.add(market.MarketItem(seller_id=11, item_type="SHIELD",
                item_name="Unverified", currency="GOLD", price=10, is_active=True))
            await db.commit()
            self.assertEqual(await get_active_listings(db), [])
