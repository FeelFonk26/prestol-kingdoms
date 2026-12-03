"""Exercise real HTTP login/link/profile flows with signed test launch data."""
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
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services import auth_api


def telegram_launch(uid):
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": uid})}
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

    async def test_telegram_to_vk_shared_character(self):
        signed = telegram_launch(1001)
        status, first = await self.post("/api/auth/telegram", {"initData": signed})
        self.assertEqual(status, 200)
        # Reopening in the same signed launch must not fail the second time.
        status, again = await self.post("/api/auth/telegram", {"initData": signed})
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], again["account_id"])
        status, code = await self.post("/api/auth/link", {}, first["token"])
        self.assertEqual(status, 200)
        self.assertEqual(code["target_platform"], "vk")
        status, second = await self.post("/api/auth/vk", {
            "launch_params": vk_launch(2001), "link_token": code["link_token"]})
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], second["account_id"])
        self.assertEqual((await self.profile(first["token"])), (await self.profile(second["token"])))
        self.assertEqual((await self.profile(first["token"]))[1]["gold"], 1000)

    async def test_vk_to_telegram_shared_character(self):
        status, first = await self.post("/api/auth/vk", {"launch_params": vk_launch(2002)})
        self.assertEqual(status, 200)
        status, code = await self.post("/api/auth/link", {}, first["token"])
        self.assertEqual(status, 200)
        status, second = await self.post("/api/auth/link/telegram", {
            "initData": telegram_launch(1002), "link_token": code["link_token"]})
        self.assertEqual(status, 200)
        self.assertEqual(first["account_id"], second["account_id"])
        self.assertEqual((await self.profile(first["token"])), (await self.profile(second["token"])))

    async def test_bad_signature_and_reused_link(self):
        status, _ = await self.post("/api/auth/telegram", {"initData": "fake"})
        self.assertEqual(status, 401)
        status, first = await self.post("/api/auth/vk", {"launch_params": vk_launch(2010)})
        self.assertEqual(status, 200)
        status, code = await self.post("/api/auth/link", {}, first["token"])
        self.assertEqual(status, 200)
        request = {"initData": telegram_launch(1010), "link_token": code["link_token"]}
        status, _ = await self.post("/api/auth/link/telegram", request)
        self.assertEqual(status, 200)
        status, _ = await self.post("/api/auth/link/telegram", request)
        self.assertEqual(status, 400)

    async def test_preexisting_characters_never_merge_without_consent(self):
        # If both platforms registered independently, keep all progress.
        status, telegram = await self.post("/api/auth/telegram",
                                           {"initData": telegram_launch(3030)})
        self.assertEqual(status, 200)
        status, vk = await self.post("/api/auth/vk",
                                     {"launch_params": vk_launch(4040)})
        self.assertEqual(status, 200)
        self.assertNotEqual(telegram["account_id"], vk["account_id"])
        telegram_before = await self.profile(telegram["token"])
        vk_before = await self.profile(vk["token"])
        status, code = await self.post("/api/auth/link", {}, telegram["token"])
        self.assertEqual(status, 200)
        status, result = await self.post("/api/auth/vk", {
            "launch_params": vk_launch(4040), "link_token": code["link_token"]})
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "account_conflict")
        self.assertEqual(await self.profile(telegram["token"]), telegram_before)
        self.assertEqual(await self.profile(vk["token"]), vk_before)

        # The reverse linking direction must also fail safely.
        status, reverse = await self.post("/api/auth/link", {}, vk["token"])
        self.assertEqual(status, 200)
        status, result = await self.post("/api/auth/link/telegram", {
            "initData": telegram_launch(3030), "link_token": reverse["link_token"]})
        self.assertEqual(status, 409)
        self.assertEqual(result["error"], "account_conflict")
        self.assertEqual(await self.profile(telegram["token"]), telegram_before)
        self.assertEqual(await self.profile(vk["token"]), vk_before)

    async def test_signed_status_does_not_create_new_characters(self):
        for platform, signed_body, login_endpoint, login_body in (
            ("telegram", {"platform":"telegram", "initData":telegram_launch(9090)},
             "/api/auth/telegram", {"initData":telegram_launch(9090)}),
            ("vk", {"platform":"vk", "launch_params":vk_launch(8080)},
             "/api/auth/vk", {"launch_params":vk_launch(8080)}),
        ):
            with self.subTest(platform=platform):
                status, result = await self.post("/api/auth/status", signed_body)
                self.assertEqual(status, 200)
                self.assertEqual(result, {"recognized": False})
                # Probing alone cannot populate account mappings or characters.
                async with self.sessions() as db:
                    count = await db.execute(__import__("sqlalchemy").select(
                        __import__("sqlalchemy").func.count()).select_from(
                        platform_identity.PlatformIdentity))
                    self.assertEqual(count.scalar_one(), 0 if platform == "telegram" else 1)
                status, account = await self.post(login_endpoint, login_body)
                self.assertEqual(status, 200)
                status, result = await self.post("/api/auth/status", signed_body)
                self.assertEqual(status, 200)
                self.assertEqual(result, {"recognized": True})
                self.assertEqual((await self.profile(account["token"]))[0], 200)

    async def test_unsigned_status_cannot_enumerate_identity(self):
        status, response = await self.post("/api/auth/status", {
            "platform":"telegram", "initData":"unverified"})
        self.assertEqual(status, 401)
        self.assertEqual(response["error"], "authentication_failed")
        status, response = await self.post("/api/auth/status", {
            "platform":"vk", "launch_params": "vk_app_id=54935736&vk_user_id=123"})
        self.assertEqual(status, 401)
