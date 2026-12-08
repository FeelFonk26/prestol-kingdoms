"""Real PostgreSQL HTTP market actions shared by linked Telegram/VK identities."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from urllib.parse import urlencode
from uuid import uuid4
from unittest.mock import AsyncMock, patch

os.environ.setdefault("BOT_TOKEN", "test-token")
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services import auth_api, vk_bot
from services.chat_onboarding import (
    create_from_chat, issue_link_from_chat, stage_link_from_chat,
    confirm_staged_link_from_chat, approve_link_from_source,
)
from services.inventory import grant_item


def telegram_launch(uid):
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid})}
    payload = chr(10).join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", b"test-token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def vk_launch(uid):
    fields = {"vk_app_id": "54935736", "vk_user_id": str(uid),
              "vk_language": "ru", "vk_ts": str(int(time.time()))}
    signed = urlencode(sorted(fields.items()))
    signature = base64.urlsafe_b64encode(
        hmac.new(b"test-vk-secret", signed.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    return signed + "&sign=" + signature


@unittest.skipUnless(os.getenv("PRESTOL_TEST_POSTGRES_URL"),
                     "Requires disposable PostgreSQL test database")
class SharedMarketHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        url = os.environ["PRESTOL_TEST_POSTGRES_URL"]
        if not url.startswith("postgresql+asyncpg://"):
            self.fail("Test requires PostgreSQL")
        self.schema = "prestol_http_market_" + uuid4().hex
        self.admin = create_async_engine(url)
        async with self.admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{self.schema}"'))
        self.engine = create_async_engine(
            url, connect_args={"server_settings": {"search_path": self.schema}},
            pool_pre_ping=True)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False,
                                           autoflush=False)
        self.old_sessions = auth_api.AsyncSessionLocal
        self.old_secret = auth_api.settings.VK_APP_SECRET
        self.old_token = auth_api.settings.BOT_TOKEN
        auth_api.AsyncSessionLocal = self.sessions
        auth_api.settings.VK_APP_SECRET = "test-vk-secret"
        auth_api.settings.BOT_TOKEN = "test-token"
        app = web.Application()
        auth_api.register_auth_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 601)
            await create_from_chat(db, "telegram", 602)
        for from_id, to_id in ((601, 701), (602, 702)):
            async with self.sessions() as db, db.begin():
                code, platform = await issue_link_from_chat(db, "telegram", from_id)
                self.assertEqual(platform, "vk")
                staged = await stage_link_from_chat(db, code, "vk", to_id)
                await confirm_staged_link_from_chat(db, "vk", to_id, staged.request_ref)
                await approve_link_from_source(db, "telegram", from_id, to_id,
                                               staged.request_ref)
        self.seller_tg = await self.login("telegram", 601)
        self.seller_vk = await self.login("vk", 701)
        self.buyer_tg = await self.login("telegram", 602)
        self.buyer_vk = await self.login("vk", 702)
        async with self.sessions() as db:
            seller = await db.get(user.User, 601)
            await grant_item(db, seller, "SHIELD", "http-market-grant")
            await db.commit()

    async def asyncTearDown(self):
        await self.client.close()
        auth_api.AsyncSessionLocal = self.old_sessions
        auth_api.settings.VK_APP_SECRET = self.old_secret
        auth_api.settings.BOT_TOKEN = self.old_token
        await self.engine.dispose()
        async with self.admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA "{self.schema}" CASCADE'))
        await self.admin.dispose()

    async def login(self, platform, uid):
        if platform == "telegram":
            url, body = "/api/auth/telegram", {"initData": telegram_launch(uid)}
        else:
            url, body = "/api/auth/vk", {"launch_params": vk_launch(uid)}
        response = await self.client.post(url, json=body)
        payload = await response.json()
        self.assertEqual(response.status, 200, payload)
        return payload["token"]

    async def action(self, token, action, request_id=None, **kwargs):
        response = await self.client.post(
            "/api/player/action",
            json={"request_id": request_id or str(uuid4()), "action": action, **kwargs},
            headers={"Authorization": "Bearer " + token})
        return response.status, await response.json()

    async def overview(self, token):
        response = await self.client.get(
            "/api/player/market",
            headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def vk_message(self, uid, content, message_id):
        message = {"from_id": uid, "peer_id": uid, "id": message_id,
                   "text": content}
        with (
            patch.object(vk_bot.settings, "ENABLE_PLATFORM_AUTH", True),
            patch.object(vk_bot, "AsyncSessionLocal", self.sessions),
            patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as sent,
        ):
            await vk_bot.handle_message(None, message)
            sent.assert_awaited_once()
            return sent.await_args.kwargs["message"]

    async def test_vk_chat_commands_trade_with_same_tg_mini_app_inventory(self):
        sold = await self.vk_message(701, "/sell SHIELD 40 GOLD", 501)
        self.assertIn("Предмет выставлен", sold)
        listing_id = (await self.overview(self.seller_tg))["listings"][0]["id"]
        purchase = await self.vk_message(702, f"/buy {listing_id}", 502)
        self.assertIn("Покупка завершена", purchase)
        duplicate = await self.vk_message(702, f"/buy {listing_id}", 502)
        self.assertEqual(duplicate, purchase)
        buyer_market = await self.overview(self.buyer_tg)
        self.assertEqual(buyer_market["inventory"],
                         [{"type": "SHIELD", "available": 1, "reserved": 0}])
        self.assertEqual(buyer_market["listings"], [])
        async with self.sessions() as db:
            seller = await db.get(user.User, 601)
            buyer = await db.get(user.User, 602)
            self.assertEqual((seller.gold_coins, buyer.gold_coins), (1040, 960))

    async def test_sale_from_telegram_purchase_from_vk_and_replay_from_tg(self):
        status, sold = await self.action(self.seller_tg, "market_sell",
            item_type="SHIELD", currency="GOLD", price=40)
        self.assertEqual(status, 200)
        self.assertTrue(sold["ok"], sold)
        seller_tg_market = await self.overview(self.seller_tg)
        seller_vk_market = await self.overview(self.seller_vk)
        self.assertEqual(seller_tg_market, seller_vk_market)
        listing_id = seller_tg_market["listings"][0]["id"]
        buyer_vk_market = await self.overview(self.buyer_vk)
        self.assertFalse(buyer_vk_market["listings"][0]["mine"])
        self.assertEqual(buyer_vk_market["listings"][0]["id"], listing_id)

        receipt = str(uuid4())
        status, purchase = await self.action(self.buyer_vk, "market_buy", receipt,
                                              listing_id=listing_id)
        self.assertEqual(status, 200)
        self.assertTrue(purchase["ok"], purchase)
        status, replay = await self.action(self.buyer_tg, "market_buy", receipt,
                                            listing_id=listing_id)
        self.assertEqual((status, replay), (200, purchase))
        self.assertEqual(purchase["gold"], 960)
        async with self.sessions() as db:
            seller = await db.get(user.User, 601)
            buyer = await db.get(user.User, 602)
            self.assertEqual((seller.gold_coins, buyer.gold_coins), (1040, 960))
            self.assertEqual((await db.execute(select(market.OwnedItem))).scalar_one().owner_id, 602)
            self.assertEqual((await db.execute(select(market.MarketEscrow))).scalars().all(), [])
        profile = await self.client.get("/api/player/profile",
            headers={"Authorization": "Bearer " + self.buyer_tg})
        self.assertEqual((await profile.json())["inventory"],
                         [{"type": "SHIELD", "available": 1, "reserved": 0}])

    async def test_two_simultaneous_minicli_buy_requests_charge_linked_hero_once(self):
        status, offered = await self.action(self.seller_tg, "market_sell",
            item_type="SHIELD", currency="GOLD", price=40)
        self.assertEqual(status, 200)
        self.assertTrue(offered["ok"], offered)
        listing_id = (await self.overview(self.buyer_vk))["listings"][0]["id"]

        tg_result, vk_result = await asyncio.wait_for(asyncio.gather(
            self.action(self.buyer_tg, "market_buy", listing_id=listing_id),
            self.action(self.buyer_vk, "market_buy", listing_id=listing_id),
        ), timeout=20)
        self.assertEqual((tg_result[0], vk_result[0]), (200, 200))
        self.assertEqual(int(tg_result[1]["ok"]) + int(vk_result[1]["ok"]), 1)
        async with self.sessions() as db:
            seller = await db.get(user.User, 601)
            buyer = await db.get(user.User, 602)
            self.assertEqual((seller.gold_coins, buyer.gold_coins), (1040, 960))
            self.assertEqual(
                (await db.execute(select(market.OwnedItem))).scalar_one().owner_id, 602)
            self.assertEqual(
                (await db.execute(select(market.MarketEscrow))).scalars().all(), [])

    async def test_cancel_in_vk_replays_in_tg_without_duplicating_item(self):
        status, sold = await self.action(self.seller_tg, "market_sell",
            item_type="SHIELD", currency="GOLD", price=40)
        self.assertTrue(sold["ok"], sold)
        listing_id = (await self.overview(self.seller_tg))["listings"][0]["id"]
        receipt = str(uuid4())
        status, canceled = await self.action(self.seller_vk, "market_cancel", receipt,
                                              listing_id=listing_id)
        self.assertEqual(status, 200)
        self.assertTrue(canceled["ok"], canceled)
        status, replay = await self.action(self.seller_tg, "market_cancel", receipt,
                                            listing_id=listing_id)
        self.assertEqual((status, replay), (200, canceled))
        status, declined = await self.action(self.buyer_vk, "market_buy",
                                             listing_id=listing_id)
        self.assertEqual(status, 200)
        self.assertFalse(declined["ok"])
        seller_market = await self.overview(self.seller_vk)
        self.assertEqual(seller_market["inventory"],
                         [{"type": "SHIELD", "available": 1, "reserved": 0}])
        self.assertEqual(seller_market["listings"], [])
        async with self.sessions() as db:
            self.assertEqual((await db.get(user.User, 601)).gold_coins, 1000)
            self.assertEqual((await db.get(user.User, 602)).gold_coins, 1000)

    async def test_conflicting_request_id_never_reuses_receipt_for_other_action(self):
        receipt = str(uuid4())
        status, offered = await self.action(self.seller_tg, "market_sell", receipt,
            item_type="SHIELD", currency="GOLD", price=40)
        self.assertEqual(status, 200)
        self.assertTrue(offered["ok"])
        status, rejected = await self.action(self.seller_vk, "market_sell", receipt,
            item_type="SHIELD", currency="GOLD", price=50)
        self.assertEqual((status, rejected["error"]), (400, "action_rejected"))
        self.assertEqual(len((await self.overview(self.seller_tg))["listings"]), 1)
