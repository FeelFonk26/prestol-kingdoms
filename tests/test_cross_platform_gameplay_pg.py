"""PostgreSQL HTTP integration: VK and TG must spend from exactly one wallet."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import base64
import hashlib
import hmac
import json
import time
import unittest
from urllib.parse import urlencode
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services import auth_api
from services.chat_onboarding import (
    create_from_chat, issue_link_from_chat, stage_link_from_chat,
    confirm_staged_link_from_chat, approve_link_from_source, entry_state,
)


def tg_signed(uid):
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid})}
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.new(b"WebAppData", b"test-token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def vk_signed(uid):
    fields = {"vk_app_id": "54935736", "vk_user_id": str(uid),
              "vk_ts": str(int(time.time()))}
    signed = urlencode(sorted(fields.items()))
    sig = base64.urlsafe_b64encode(
        hmac.new(b"test-vk-secret", signed.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    return signed + "&sign=" + sig


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"),
                     "Dedicated PostgreSQL integration test database required")
class CrossPlatformGameplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(os.environ["TEST_POSTGRES_URL"])
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)
        self.old_factory = auth_api.AsyncSessionLocal
        self.old_secret = auth_api.settings.VK_APP_SECRET
        self.old_bot_token = auth_api.settings.BOT_TOKEN
        auth_api.AsyncSessionLocal = self.sessions
        auth_api.settings.VK_APP_SECRET = "test-vk-secret"
        auth_api.settings.BOT_TOKEN = "test-token"
        app = web.Application()
        auth_api.register_auth_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.tg_uid = uuid4().int % 2**62 + 1
        self.vk_uid = uuid4().int % 2**62 + 1

    async def asyncTearDown(self):
        await self.client.close()
        auth_api.AsyncSessionLocal = self.old_factory
        auth_api.settings.VK_APP_SECRET = self.old_secret
        auth_api.settings.BOT_TOKEN = self.old_bot_token
        await self.engine.dispose()

    async def call(self, endpoint, body, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        response = await self.client.post(endpoint, json=body, headers=headers)
        return response.status, await response.json()

    async def profile(self, token):
        response = await self.client.get("/api/player/profile",
            headers={"Authorization": "Bearer " + token})
        self.assertEqual(response.status, 200)
        return await response.json()

    async def test_vk_action_visible_in_tg_and_receipt_replayed_across_platforms(self):
        # Both chat apps identify their sender server-side before registration.
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", self.tg_uid)
            code, target = await issue_link_from_chat(db, "telegram", self.tg_uid)
            self.assertEqual(target, "vk")
            staged = await stage_link_from_chat(db, code, "vk", self.vk_uid)
            waiting = await confirm_staged_link_from_chat(db, "vk", self.vk_uid, staged.request_ref)
            self.assertEqual(waiting.status, "awaiting_owner")
            self.assertEqual((await entry_state(db, "vk", self.vk_uid)).status, "new")
            await approve_link_from_source(db, "telegram", self.tg_uid, self.vk_uid, staged.request_ref)
        status, first = await self.call("/api/auth/telegram",
                                        {"initData": tg_signed(self.tg_uid)})
        self.assertEqual(status, 200)
        status, other = await self.call("/api/auth/vk", {
            "launch_params": vk_signed(self.vk_uid)})
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], other["account_id"])
        request = {"action": "train_troops", "troop_type": "infantry",
                   "amount": 10, "request_id": str(uuid4())}
        status, purchase = await self.call("/api/player/action", request, other["token"])
        self.assertEqual(status, 200)
        self.assertTrue(purchase["ok"])
        self.assertEqual(purchase["gold"], 800)
        self.assertEqual((await self.profile(first["token"]))["gold"], 800)
        self.assertEqual((await self.profile(other["token"]))["gold"], 800)
        status, replay = await self.call("/api/player/action", request, first["token"])
        self.assertEqual(status, 200)
        self.assertEqual(replay, purchase)
        self.assertEqual((await self.profile(other["token"]))["army"]["infantry_count"], 20)
        self.assertEqual((await self.profile(first["token"]))["gold"], 800)

    async def test_daily_vip_and_cooldowns_are_shared_between_vk_and_telegram(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", self.tg_uid)
            code, _ = await issue_link_from_chat(db, "telegram", self.tg_uid)
            draft = await stage_link_from_chat(db, code, "vk", self.vk_uid)
            await confirm_staged_link_from_chat(db, "vk", self.vk_uid, draft.request_ref)
            await approve_link_from_source(db, "telegram", self.tg_uid, self.vk_uid,
                                           draft.request_ref)
            player = await db.get(user.User, self.tg_uid)
            player.diamonds = 400
        status, tg = await self.call("/api/auth/telegram", {
            "initData": tg_signed(self.tg_uid)})
        self.assertEqual(status, 200)
        status, vk = await self.call("/api/auth/vk", {
            "launch_params": vk_signed(self.vk_uid)})
        self.assertEqual(status, 200)
        self.assertEqual(tg["account_id"], vk["account_id"])

        daily = {"request_id": str(uuid4()), "action": "claim_daily"}
        status, reward = await self.call("/api/player/action", daily, tg["token"])
        self.assertEqual((status, reward["ok"], reward["gold"], reward["diamonds"]),
                         (200, True, 1500, 400))
        status, denied = await self.call("/api/player/action", {
            "request_id": str(uuid4()), "action": "claim_daily"}, vk["token"])
        self.assertEqual((status, denied["ok"], denied["gold"]), (200, False, 1500))
        status, replay = await self.call("/api/player/action", daily, vk["token"])
        self.assertEqual((status, replay), (200, reward))
        self.assertIsNotNone((await self.profile(vk["token"]))["daily_claimed_at"])

        vip = {"request_id": str(uuid4()), "action": "buy_vip",
               "plan_key": "7d"}
        status, purchased = await self.call("/api/player/action", vip, vk["token"])
        self.assertEqual((status, purchased["ok"], purchased["diamonds"]), (200, True, 105))
        status, duplicated = await self.call("/api/player/action", vip, tg["token"])
        self.assertEqual((status, duplicated), (200, purchased))
        first = await self.profile(tg["token"])
        second = await self.profile(vk["token"])
        self.assertEqual(first["account_id"], second["account_id"])
        self.assertEqual(first["gold"], second["gold"])
        self.assertEqual(first["diamonds"], second["diamonds"])
        self.assertTrue(first["is_vip"] and second["is_vip"])
        self.assertEqual(first["membership_expires_at"], second["membership_expires_at"])

    async def test_raid_in_telegram_replays_in_vk_without_second_loot_or_horns(self):
        from sqlalchemy import select, func
        from database.models.battle import BattleLog
        target_uid = uuid4().int % (2**62) + 1
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", self.tg_uid)
            code, _ = await issue_link_from_chat(db, "telegram", self.tg_uid)
            pending = await stage_link_from_chat(db, code, "vk", self.vk_uid)
            await confirm_staged_link_from_chat(db, "vk", self.vk_uid, pending.request_ref)
            await approve_link_from_source(db, "telegram", self.tg_uid, self.vk_uid,
                                           pending.request_ref)
            other = await create_from_chat(db, "vk", target_uid)
        status, tg = await self.call("/api/auth/telegram", {
            "initData": tg_signed(self.tg_uid)})
        self.assertEqual(status, 200)
        status, vk = await self.call("/api/auth/vk", {
            "launch_params": vk_signed(self.vk_uid)})
        self.assertEqual(status, 200)
        for token in (tg["token"], vk["token"]):
            resp = await self.client.get("/api/player/opponents",
                headers={"Authorization": "Bearer " + token})
            self.assertEqual(resp.status, 200)
            data = await resp.json()
            self.assertNotIn(tg["account_id"], [row["account_id"]
                             for row in data["opponents"]])
            exact = await self.client.get("/api/player/opponents?target_account_id="
                    + other.account_id,
                    headers={"Authorization": "Bearer " + token})
            self.assertEqual(exact.status, 200)
            self.assertEqual([row["account_id"] for row in
                             (await exact.json())["opponents"]], [other.account_id])
        action = {"request_id": str(uuid4()), "action": "raid",
                  "target_account_id": other.account_id}
        status, battle = await self.call("/api/player/action", action, tg["token"])
        self.assertEqual(status, 200)
        self.assertTrue(battle["ok"])
        self.assertEqual((battle["gold"], battle["raid_horns"]), (950, 2))
        status, replay = await self.call("/api/player/action", action, vk["token"])
        self.assertEqual(status, 200)
        self.assertEqual(replay, battle)
        for token in (tg["token"], vk["token"]):
            profile = await self.profile(token)
            self.assertEqual(profile["gold"], 950)
            self.assertEqual(profile["raid_horns"], 2)
            resp = await self.client.get("/api/player/battles",
                headers={"Authorization": "Bearer " + token})
            self.assertEqual(resp.status, 200)
            rows = (await resp.json())["battles"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["role"], "attacker")
            self.assertFalse(rows[0]["victory"])
        async with self.sessions() as db:
            total = (await db.execute(select(func.count()).select_from(BattleLog)
                     .where(BattleLog.attacker_id == self.tg_uid))).scalar_one()
            self.assertEqual(total, 1)
            defender = await db.get(user.User, -target_uid)
            self.assertEqual(defender.gold_coins, 1050)
