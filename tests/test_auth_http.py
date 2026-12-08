"""Real HTTP tests: Mini Apps only authenticate existing chat-registered players."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import base64
import hashlib
import hmac
import json
import time
import unittest
from urllib.parse import urlencode

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services import auth_api
from services.chat_onboarding import (
    create_from_chat, issue_link_from_chat, stage_link_from_chat,
    confirm_staged_link_from_chat, approve_link_from_source, entry_state,
)
from services.platform_accounts import AccountConflict
from services.inventory import grant_item


def telegram_launch(uid):
    fields = {
        "auth_date": str(int(time.time())),
        "user": json.dumps({"id": uid}),
        "signature": "example-ed25519-proof",
    }
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    key = hmac.new(b"WebAppData", b"test-token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


def vk_launch(uid):
    fields = {"vk_app_id": "54935736", "vk_user_id": str(uid),
              "vk_language": "ru", "vk_ts": str(int(time.time()))}
    signed = urlencode(sorted(fields.items()))
    sig = base64.urlsafe_b64encode(
        hmac.new(b"test-vk-secret", signed.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    return signed + "&sign=" + sig


class AuthHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)
        self.old_sessions = auth_api.AsyncSessionLocal
        self.old_secret = auth_api.settings.VK_APP_SECRET
        self.old_bot_token = auth_api.settings.BOT_TOKEN
        auth_api.AsyncSessionLocal = self.sessions
        auth_api.settings.VK_APP_SECRET = "test-vk-secret"
        auth_api.settings.BOT_TOKEN = "test-token"
        app = web.Application()
        auth_api.register_auth_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        auth_api.AsyncSessionLocal = self.old_sessions
        auth_api.settings.VK_APP_SECRET = self.old_secret
        auth_api.settings.BOT_TOKEN = self.old_bot_token
        await self.engine.dispose()

    async def post(self, endpoint, data, bearer=None):
        headers = {"Authorization": "Bearer " + bearer} if bearer else {}
        response = await self.client.post(endpoint, json=data, headers=headers)
        return response.status, await response.json() if response.status != 204 else None

    async def profile(self, token):
        response = await self.client.get("/api/player/profile",
            headers={"Authorization": "Bearer " + token})
        return response.status, await response.json()

    async def create(self, platform, uid):
        async with self.sessions() as db, db.begin():
            return await create_from_chat(db, platform, uid)

    async def link_chat(self, from_platform, from_id, to_platform, to_id):
        async with self.sessions() as db, db.begin():
            code, target = await issue_link_from_chat(db, from_platform, from_id)
            self.assertEqual(target, to_platform)
            staged = await stage_link_from_chat(db, code, to_platform, to_id)
            waiting = await confirm_staged_link_from_chat(db, to_platform, to_id, staged.request_ref)
            self.assertEqual(waiting.status, "awaiting_owner")
            self.assertEqual((await entry_state(db, to_platform, to_id)).status, "new")
            return await approve_link_from_source(db, from_platform, from_id, to_id, staged.request_ref)

    async def login(self, platform, uid):
        if platform == "telegram":
            return await self.post("/api/auth/telegram", {"initData": telegram_launch(uid)})
        return await self.post("/api/auth/vk", {"launch_params": vk_launch(uid)})

    async def test_mini_app_cannot_register_on_its_own(self):
        for i, (platform, uid) in enumerate((("telegram", 1001), ("vk", 2001))):
            body = ({"platform": "telegram", "initData": telegram_launch(uid)}
                    if platform == "telegram" else
                    {"platform": "vk", "launch_params": vk_launch(uid)})
            status, probe = await self.post("/api/auth/status", body)
            self.assertEqual(status, 200)
            self.assertEqual(probe["recognized"], False)
            self.assertEqual(probe["platform"], platform)
            self.assertEqual(probe["chat_url"],
                             f"https://t.me/{auth_api.settings.BOT_USERNAME}"
                             if platform == "telegram" else None)
            status, result = await self.login(platform, uid)
            self.assertEqual(status, 409)
            self.assertEqual(result["error"], "registration_required")
            async with self.sessions() as db:
                count = (await db.execute(
                    select(func.count()).select_from(user.User)
                )).scalar_one()
                accounts = (await db.execute(
                    select(func.count()).select_from(platform_identity.PlayerAccount)
                )).scalar_one()
                self.assertEqual((count, accounts), (i, i))
            await self.create(platform, uid)
            status, probe = await self.post("/api/auth/status", body)
            self.assertEqual(status, 200)
            self.assertTrue(probe["recognized"])
            self.assertEqual(probe["platform"], platform)
            status, signed_in = await self.login(platform, uid)
            self.assertEqual(status, 200)
            self.assertEqual((await self.profile(signed_in["token"]))[0], 200)

    async def test_telegram_to_vk_shared_character(self):
        chat = await self.create("telegram", 1001)
        status, first = await self.login("telegram", 1001)
        self.assertEqual(status, 200)
        status, again = await self.login("telegram", 1001)
        self.assertEqual((status, again["account_id"]), (200, chat.account_id))
        await self.link_chat("telegram", 1001, "vk", 2001)
        status, second = await self.login("vk", 2001)
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], second["account_id"])
        status1, p1 = await self.profile(first["token"])
        status2, p2 = await self.profile(second["token"])
        self.assertEqual((status1, status2), (200, 200))
        self.assertEqual(p1["account_id"], p2["account_id"])
        self.assertEqual((p1["name"], p1["gold"], p1["army"], p1["base"]),
                         (p2["name"], p2["gold"], p2["army"], p2["base"]))

    async def test_vk_to_telegram_shared_character(self):
        chat = await self.create("vk", 2002)
        status, first = await self.login("vk", 2002)
        self.assertEqual(status, 200)
        linked = await self.link_chat("vk", 2002, "telegram", 1002)
        self.assertEqual(linked.account_id, chat.account_id)
        status, second = await self.login("telegram", 1002)
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], second["account_id"])
        status1, p1 = await self.profile(first["token"])
        status2, p2 = await self.profile(second["token"])
        self.assertEqual((status1, status2), (200, 200))
        self.assertEqual(p1["account_id"], p2["account_id"])
        self.assertEqual((p1["name"], p1["gold"], p1["army"], p1["base"]),
                         (p2["name"], p2["gold"], p2["army"], p2["base"]))

    async def test_linked_mini_apps_share_only_their_characters_inventory(self):
        await self.create("telegram", 1003)
        await self.create("telegram", 1004)
        await self.link_chat("telegram", 1003, "vk", 2003)
        async with self.sessions() as db, db.begin():
            owner = await db.get(user.User, 1003)
            other = await db.get(user.User, 1004)
            reserved = await grant_item(db, owner, "SHIELD", "test-listed-shield")
            await grant_item(db, owner, "SHIELD", "test-free-shield")
            await grant_item(db, other, "RESOURCE_PACK", "test-other-chest")
            listing = market.MarketItem(seller_id=1003, item_type="SHIELD", item_name="Shield", price=50)
            db.add(listing)
            await db.flush()
            db.add(market.MarketEscrow(listing_id=listing.id, item_id=reserved))

        markets = []
        for platform, uid in (("telegram", 1003), ("vk", 2003)):
            with self.subTest(platform=platform):
                status, session = await self.login(platform, uid)
                self.assertEqual(status, 200)
                status, profile = await self.profile(session["token"])
                self.assertEqual(status, 200)
                self.assertEqual(profile["inventory"], [{"type": "SHIELD", "available": 1, "reserved": 1}])
                response = await self.client.get("/api/player/market",
                    headers={"Authorization": "Bearer " + session["token"]})
                self.assertEqual(response.status, 200)
                market_view = await response.json()
                self.assertEqual(market_view["inventory"], profile["inventory"])
                self.assertEqual(len(market_view["listings"]), 1)
                self.assertTrue(market_view["listings"][0]["mine"])
                self.assertEqual(market_view["listings"][0]["type"], "SHIELD")
                self.assertNotIn("seller_id", market_view["listings"][0])
                markets.append(market_view)
        self.assertEqual(markets[0], markets[1])
        unauthorized = await self.client.get("/api/player/market")
        self.assertEqual(unauthorized.status, 401)

    async def test_invalid_signatures_and_expired_or_reused_codes(self):
        status, _ = await self.post("/api/auth/telegram", {"initData": "fake"})
        self.assertEqual(status, 401)
        await self.create("vk", 2010)
        async with self.sessions() as db, db.begin():
            code, target = await issue_link_from_chat(db, "vk", 2010)
            self.assertEqual(target, "telegram")
            staged = await stage_link_from_chat(db, code, "telegram", 1010)
            await confirm_staged_link_from_chat(db, "telegram", 1010, staged.request_ref)
            self.assertEqual((await entry_state(db, "telegram", 1010)).status, "new")
            await approve_link_from_source(db, "vk", 2010, 1010, staged.request_ref)
            with self.assertRaises(ValueError):
                await stage_link_from_chat(db, code, "telegram", 1011)
        # A session cannot be claimed using an unsigned numeric user ID.
        status, response = await self.post("/api/auth/status", {
            "platform": "vk", "launch_params": "vk_app_id=54935736&vk_user_id=2010"})
        self.assertEqual(status, 401)

    async def test_two_independent_heroes_never_merge(self):
        left = await self.create("telegram", 3030)
        right = await self.create("vk", 4040)
        async with self.sessions() as db, db.begin():
            code, target = await issue_link_from_chat(db, "telegram", 3030)
            self.assertEqual(target, "vk")
            with self.assertRaises(AccountConflict):
                await stage_link_from_chat(db, code, "vk", 4040)
            self.assertEqual((await entry_state(db, "vk", 4040)).account_id,
                             right.account_id)
            self.assertEqual((await entry_state(db, "telegram", 3030)).account_id,
                             left.account_id)

    async def test_signed_mini_app_token_cannot_bypass_chat_linking(self):
        await self.create("vk", 2002)
        async with self.sessions() as db, db.begin():
            code, _ = await issue_link_from_chat(db, "vk", 2002)
        status, result = await self.post("/api/auth/vk", {
            "launch_params": vk_launch(2002), "link_token": code})
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "chat_link_required")

    async def test_mini_app_cannot_confirm_telegram_link_directly(self):
        await self.create("vk", 2002)
        async with self.sessions() as db, db.begin():
            token, _ = await issue_link_from_chat(db, "vk", 2002)
        status, result = await self.post("/api/auth/link/telegram", {
            "initData": telegram_launch(1002), "link_token": token
        })
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "chat_link_required")
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "telegram", 1002)).status, "new")

    async def test_unsigned_status_cannot_enumerate_identity(self):
        for platform, body in (
            ("telegram", {"platform": "telegram", "initData": "unverified"}),
            ("vk", {"platform": "vk", "launch_params": "vk_app_id=54935736&vk_user_id=123"}),
        ):
            with self.subTest(platform=platform):
                status, result = await self.post("/api/auth/status", body)
                self.assertEqual(status, 401)
                self.assertEqual(result["error"], "authentication_failed")

    async def test_vk_chat_url_uses_configured_group_without_registration(self):
        old_group = auth_api.settings.VK_GROUP_ID
        try:
            auth_api.settings.VK_GROUP_ID = 123456
            status, response = await self.post("/api/auth/status", {
                "platform": "vk", "launch_params": vk_launch(9876)
            })
            self.assertEqual(status, 200)
            self.assertFalse(response["recognized"])
            self.assertEqual(response["chat_url"], "https://vk.me/club123456")
            async with self.sessions() as db:
                self.assertEqual((await entry_state(db, "vk", 9876)).status, "new")
        finally:
            auth_api.settings.VK_GROUP_ID = old_group

    async def test_telegram_mini_app_can_generate_vk_chat_ref_link(self):
        old_group = auth_api.settings.VK_GROUP_ID
        try:
            auth_api.settings.VK_GROUP_ID = 654321
            await self.create("telegram", 3333)
            status, logged = await self.login("telegram", 3333)
            self.assertEqual(status, 200)
            status, link = await self.post(
                "/api/auth/link", {}, bearer=logged["token"]
            )
            self.assertEqual(status, 200)
            self.assertEqual(link["target_platform"], "vk")
            self.assertEqual(link["chat_url"],
                             "https://vk.me/club654321?ref=bind_" + link["link_token"])
            self.assertEqual(len(link["link_token"]), 43)
            async with self.sessions() as db:
                self.assertEqual((await entry_state(db, "telegram", 3333)).status, "ready")
        finally:
            auth_api.settings.VK_GROUP_ID = old_group

    async def test_explicit_named_signup_in_both_mini_apps(self):
        for platform, uid, name in (
            ("telegram", 71101, "Князь Всеволод"),
            ("vk", 82202, "Король Генрих"),
        ):
            identity = ({"platform": "telegram", "initData": telegram_launch(uid)}
                        if platform == "telegram" else
                        {"platform": "vk", "launch_params": vk_launch(uid)})
            status, before = await self.post("/api/auth/status", identity)
            self.assertEqual((status, before["recognized"]), (200, False))
            status, preview = await self.post("/api/auth/register/preview",
                                               {**identity, "name": name})
            self.assertEqual(status, 200)
            self.assertEqual(preview["name"], name)
            self.assertEqual(len(preview["reference"]), 24)
            status, probe = await self.post("/api/auth/status", identity)
            self.assertEqual((status, probe["recognized"]), (200, False))
            async with self.sessions() as db:
                self.assertIsNone(await db.get(platform_identity.PlatformIdentity, (platform, uid)))
                self.assertIsNone(await db.get(user.User, uid if platform == "telegram" else -uid))
            status, done = await self.post("/api/auth/register/confirm", {
                **identity, "reference": preview["reference"]
            })
            self.assertEqual(status, 200)
            self.assertEqual(done["name"], name)
            self.assertTrue(done["token"])
            status, profile = await self.profile(done["token"])
            self.assertEqual(status, 200)
            self.assertEqual(profile["name"], name)
            self.assertEqual(profile["account_id"], done["account_id"])
            self.assertEqual(profile["gold"], auth_api.settings.STARTING_GOLD)
            status, replay = await self.post("/api/auth/register/confirm", {
                **identity, "reference": preview["reference"]
            })
            self.assertEqual((status, replay["error"]), (409, "registration_rejected"))
            status, relogged = await self.login(platform, uid)
            self.assertEqual((status, relogged["account_id"]), (200, done["account_id"]))
        async with self.sessions() as db:
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 2)

    async def test_mini_app_registration_is_bound_to_signed_owner_and_current_name(self):
        owner = {"platform": "telegram", "initData": telegram_launch(901)}
        stranger = {"platform": "telegram", "initData": telegram_launch(902)}
        status, preview = await self.post("/api/auth/register/preview", {
            **owner, "name": "Князь Андрей"
        })
        self.assertEqual(status, 200)
        status, forged = await self.post("/api/auth/register/confirm", {
            **stranger, "reference": preview["reference"]
        })
        self.assertEqual((status, forged["error"]), (409, "registration_rejected"))
        status, invalid = await self.post("/api/auth/register/preview", {
            **owner, "name": "<img src=x>"
        })
        self.assertEqual((status, invalid["error"]), (409, "registration_rejected"))
        status, unsigned = await self.post("/api/auth/register/preview", {
            "platform": "vk", "launch_params": "vk_user_id=123", "name": "Подмена"
        })
        self.assertEqual((status, unsigned["error"]), (401, "authentication_failed"))
        status, done = await self.post("/api/auth/register/confirm", {
            **owner, "reference": preview["reference"]
        })
        self.assertEqual((status, done["name"]), (200, "Князь Андрей"))
        status, unauthorized = await self.post("/api/auth/register/confirm", {
            "platform": "telegram", "initData": "invalid",
            "reference": preview["reference"]
        })
        self.assertEqual((status, unauthorized["error"]), (401, "authentication_failed"))
        async with self.sessions() as db:
            self.assertIsNone(await db.get(user.User, 902))
            self.assertIsNone(await db.get(user.User, 123))

    async def test_signed_draft_cancel_never_grants_starter_resources(self):
        identity = {"platform": "vk", "launch_params": vk_launch(44321)}
        status, staged = await self.post("/api/auth/register/preview", {
            **identity, "name": "Королева Елена"
        })
        self.assertEqual(status, 200)
        status, done = await self.post("/api/auth/register/cancel", {
            **identity, "reference": staged["reference"]
        })
        self.assertEqual((status, done), (204, None))
        status, rejected = await self.post("/api/auth/register/confirm", {
            **identity, "reference": staged["reference"]
        })
        self.assertEqual((status, rejected["error"]), (409, "registration_rejected"))
        async with self.sessions() as db:
            self.assertIsNone(await db.get(user.User, -44321))
            self.assertIsNone(await db.get(platform_identity.PlatformIdentity, ("vk", 44321)))
        status, probe = await self.post("/api/auth/status", identity)
        self.assertEqual((status, probe["recognized"]), (200, False))

    async def test_pvp_targets_paginate_and_require_signed_game_session(self):
        for uid in range(51000, 51025):
            await self.create("telegram", uid)
        status, signed = await self.login("telegram", 51000)
        self.assertEqual(status, 200)
        headers = {"Authorization": "Bearer " + signed["token"]}
        for path in ("/api/player/opponents", "/api/player/battles"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 401)
        first_response = await self.client.get("/api/player/opponents", headers=headers)
        self.assertEqual(first_response.status, 200)
        first = await first_response.json()
        self.assertEqual(len(first["opponents"]), 20)
        self.assertTrue(first["next_after"])
        self.assertNotIn(signed["account_id"],
                         [item["account_id"] for item in first["opponents"]])
        second_response = await self.client.get(
            "/api/player/opponents?after=" + first["next_after"],
            headers=headers)
        self.assertEqual(second_response.status, 200)
        second = await second_response.json()
        self.assertEqual(len(second["opponents"]), 4)
        self.assertIsNone(second["next_after"])
        first_ids = {item["account_id"] for item in first["opponents"]}
        second_ids = {item["account_id"] for item in second["opponents"]}
        self.assertFalse(first_ids.intersection(second_ids))
        target = second["opponents"][0]["account_id"]
        exact = await self.client.get(
            "/api/player/opponents?target_account_id=" + target,
            headers=headers)
        self.assertEqual([row["account_id"] for row in
                          (await exact.json())["opponents"]], [target])
        battles = await self.client.get("/api/player/battles", headers=headers)
        self.assertEqual((await battles.json())["battles"], [])

    async def test_rankings_share_registered_characters_without_leaking_ids(self):
        for uid in (61001, 61002, 61003):
            await self.create("telegram", uid)
        async with self.sessions() as db, db.begin():
            for uid, name, gold, troops, castle in (
                (61001, "Русский князь", 8000, 15, 2),
                (61002, "Английский король", 12000, 20, 4),
                (61003, "Византийский воин", 1000, 80, 1),
            ):
                player = await db.get(user.User, uid)
                player.full_name = name
                player.gold_coins = gold
                soldier = await db.get(army.UserArmy, uid)
                soldier.infantry_count = troops
                soldier.archer_count = 0
                fortress = await db.get(base.UserBase, uid)
                fortress.hq_level = castle
        response = await self.client.get("/api/player/leaderboard")
        self.assertEqual(response.status, 401)
        status, signed = await self.login("telegram", 61001)
        self.assertEqual(status, 200)
        headers = {"Authorization": "Bearer " + signed["token"]}
        response = await self.client.get("/api/player/leaderboard?mode=gold", headers=headers)
        self.assertEqual(response.status, 200)
        richest = (await response.json())["players"]
        self.assertEqual(richest[0]["name"], "Английский король")
        self.assertEqual(richest[0]["score"], 12000)
        self.assertEqual(richest[0]["rank"], 1)
        self.assertNotIn("account_id", richest[0])
        self.assertNotIn("telegram_id", richest[0])
        response = await self.client.get("/api/player/leaderboard?mode=army", headers=headers)
        self.assertEqual((await response.json())["players"][0]["name"], "Византийский воин")
        response = await self.client.get("/api/player/leaderboard?mode=castle", headers=headers)
        self.assertEqual((await response.json())["players"][0]["name"], "Английский король")
        response = await self.client.get("/api/player/leaderboard?mode=invalid", headers=headers)
        self.assertEqual(response.status, 400)

    async def test_profile_avatar_is_private_and_bound_to_linked_telegram(self):
        from unittest.mock import AsyncMock, patch
        from services.profile_avatar import fetch_telegram_avatar
        uid = 741229
        await self.create("telegram", uid)
        status, signed = await self.login("telegram", uid)
        self.assertEqual(status, 200)
        unauthorized = await self.client.get("/api/player/avatar")
        self.assertEqual(unauthorized.status, 401)
        avatar = b"\xff\xd8\xff" + b"image-bytes"
        with patch("services.profile_avatar.fetch_telegram_avatar",
                   new_callable=AsyncMock, return_value=avatar) as fetch:
            response = await self.client.get("/api/player/avatar",
                headers={"Authorization": "Bearer " + signed["token"]})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "image/jpeg")
            self.assertEqual(await response.read(), avatar)
            self.assertEqual(response.headers["Cache-Control"], "private, no-store")
            self.assertNotIn("test-token", str(response.headers))
            fetch.assert_awaited_once_with(uid, "test-token")

        with patch("services.profile_avatar.fetch_telegram_avatar",
                   new_callable=AsyncMock, return_value=None):
            missing = await self.client.get("/api/player/avatar",
                headers={"Authorization": "Bearer " + signed["token"]})
            self.assertEqual(missing.status, 204)

    async def test_vkontakte_only_avatar_does_not_guess_telegram_identity(self):
        from unittest.mock import AsyncMock, patch
        uid = 741230
        await self.create("vk", uid)
        status, signed = await self.login("vk", uid)
        self.assertEqual(status, 200)
        pstatus, profile = await self.profile(signed["token"])
        self.assertEqual(pstatus, 200)
        self.assertEqual(profile["platform"], "vk")
        self.assertEqual(profile["platform_external_id"], uid)
        with patch("services.profile_avatar.fetch_telegram_avatar",
                   new_callable=AsyncMock) as fetch:
            response = await self.client.get("/api/player/avatar",
                headers={"Authorization": "Bearer " + signed["token"]})
            self.assertEqual(response.status, 204)
            fetch.assert_not_awaited()

    async def test_profile_avatar_rejects_untrusted_image_content(self):
        from unittest.mock import AsyncMock, patch
        uid = 741231
        await self.create("telegram", uid)
        _, signed = await self.login("telegram", uid)
        with patch("services.profile_avatar.fetch_telegram_avatar",
                   new_callable=AsyncMock, return_value=b"<script>fake</script>"):
            response = await self.client.get("/api/player/avatar",
                headers={"Authorization": "Bearer " + signed["token"]})
            self.assertEqual(response.status, 204)
