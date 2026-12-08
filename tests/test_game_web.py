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
        response = await self.client.get("/pilot/game")
        self.assertEqual(response.status, 200)
        html = await response.text()
        self.assertIn('src="platform-auth.js"', html)
        self.assertIn('src="shared-game.js"', html)
        self.assertIn('src="world-map.js"', html)
        self.assertIn('href="world-map.css"', html)
        self.assertIn('data-tab="tab-world"', html)
        self.assertNotIn('src="app.js"', html)
        self.assertNotIn("supabase", html.lower())
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    async def test_scripts_and_components_are_served(self):
        for path in ("/platform-auth.js", "/shared-game.js",
                     "/style.css", "/pilot/style.css", "/pilot/platform-auth.js",
                     "/pilot/shared-game.js", "/pilot/world-map.js",
                     "/pilot/world-map.css", "/pilot/components/world-ru.html",
                     "/pilot/components/citadel-ru.html",
                     "/pilot/components/barracks-ru.html", "/components/citadel.html",
                     "/components/barracks.html", "/components/citadel-ru.html",
                     "/components/barracks-ru.html"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertEqual(response.status, 200)

    async def test_legacy_client_is_not_published_by_api(self):
        for path in ("/app.js", "/index.html", "/components/../app.js", "/pilot/app.js", "/pilot/index.html"):
            with self.subTest(path=path):
                response = await self.client.get(path)
                self.assertIn(response.status, (403, 404))

    async def test_russian_game_cards_keep_server_action_element_ids(self):
        for name, needed_id, translation in (
            ("citadel-ru", 'id="btn-collect-mine"', "Золотая шахта"),
            ("barracks-ru", 'id="btn-upgrade-barracks"', "Найм войск"),
        ):
            response = await self.client.get("/components/" + name + ".html")
            self.assertEqual(response.status, 200)
            component = await response.text()
            self.assertIn(needed_id, component)
            self.assertIn(translation, component)
        response = await self.client.get("/shared-game.js")
        script = await response.text()
        self.assertIn("components/'+name+'-ru.html", script)
        self.assertIn("'market','world'", script)
        response = await self.client.get("/pilot/components/world-ru.html")
        content = await response.text()
        self.assertIn('id="world-map-stage"', content)
        self.assertIn('id="world-city-layer"', content)
        self.assertIn("исторические границы не показаны", content)

    async def test_pilot_assets_are_separate_from_root(self):
        for url in ("/pilot/game", "/pilot/style.css", "/pilot/shared-game.js",
                    "/pilot/assets/coin.png", "/pilot/components/barracks-ru.html"):
            with self.subTest(url=url):
                response = await self.client.get(url)
                self.assertEqual(response.status, 200)
