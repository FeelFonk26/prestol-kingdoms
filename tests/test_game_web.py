"""The shared platform UI must not load legacy direct-write game code."""
import os
import unittest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

os.environ.setdefault("BOT_TOKEN", "test-token")
from services.game_web import register_game_routes


class GameWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        register_game_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_authenticated_entry_loads_without_legacy_scripts(self):
        response = await self.client.get("/game")
        self.assertEqual(response.status, 200)
        html = await response.text()
        self.assertIn('src="platform-auth.js"', html)
        self.assertIn('src="shared-game.js"', html)
        self.assertNotIn('src="app.js"', html)
        self.assertNotIn("supabase", html.lower())
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    async def test_scripts_and_components_are_served(self):
        for path in ("/platform-auth.js", "/shared-game.js",
                     "/style.css", "/components/citadel.html",
                     "/components/barracks.html"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status, 200)

    async def test_legacy_client_is_not_published_by_api(self):
        for path in ("/app.js", "/index.html", "/components/../app.js"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertIn(response.status, (403, 404))
