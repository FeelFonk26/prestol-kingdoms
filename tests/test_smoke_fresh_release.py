"""Read-only release probe: detect wrong API, missing UI or exposed data."""
import os
import unittest
import socket

os.environ.setdefault("BOT_TOKEN", "test-token")
from aiohttp import web
from aiohttp.test_utils import TestServer
from scripts.smoke_fresh_release import (
    STATIC_ROUTES, RESTRICTED_ROUTES, REQUIRED_RELEASE_MARKERS, safe_origin, smoke_http,
)


class FreshReleaseHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.health_header = True
        self.broken_asset = None
        self.stale_asset = None
        self.exposed_endpoint = None
        app = web.Application()

        async def health(request):
            headers = {"X-Prestol-Platform": "shared"} if self.health_header else {}
            return web.json_response({"status": "ok", "service": "prestol-api"},
                                     headers=headers)

        async def asset(request):
            if request.path == self.broken_asset:
                return web.Response(status=404)
            headers = {"Cache-Control": "no-store"} if request.path in (
                "/pilot/game", "/pilot/style.css",
                "/pilot/platform-auth.js", "/pilot/shared-game.js",
                "/pilot/world-map.js", "/pilot/world-map.css"
            ) else {}
            markers = () if request.path == self.stale_asset else REQUIRED_RELEASE_MARKERS.get(request.path, ())
            return web.Response(body=b"tested-asset " + b" ".join(markers), headers=headers)

        async def protected(request):
            return web.json_response({"error": "unauthorized"}, status=(
                200 if request.path == self.exposed_endpoint else 401
            ))

        app.router.add_get("/api/health", health)
        for path in STATIC_ROUTES:
            app.router.add_get(path, asset)
        for path in RESTRICTED_ROUTES:
            app.router.add_get(path, protected)
        self.server = TestServer(app)
        await self.server.start_server()
        self.origin = str(self.server.make_url("/")).rstrip("/")

    async def asyncTearDown(self):
        await self.server.close()

    async def test_complete_shared_api_and_assets_pass(self):
        self.assertEqual(await smoke_http(self.origin),
                         1 + len(STATIC_ROUTES) + len(RESTRICTED_ROUTES))

    async def test_old_api_health_cannot_masquerade_as_new_world(self):
        self.health_header = False
        with self.assertRaisesRegex(RuntimeError, "shared API health"):
            await smoke_http(self.origin)

    async def test_missing_shared_market_component_blocks_release(self):
        self.broken_asset = "/pilot/components/market-ru.html"
        with self.assertRaisesRegex(RuntimeError, "market-ru"):
            await smoke_http(self.origin)

    async def test_missing_world_component_blocks_release(self):
        self.broken_asset = "/pilot/components/world-ru.html"
        with self.assertRaisesRegex(RuntimeError, "world-ru"):
            await smoke_http(self.origin)

    async def test_old_integration_html_200_still_blocks_release(self):
        self.stale_asset = "/pilot/game"
        with self.assertRaisesRegex(RuntimeError, "stale shared Mini App release"):
            await smoke_http(self.origin)

    async def test_exposed_profile_blocks_release(self):
        self.exposed_endpoint = "/api/player/profile"
        with self.assertRaisesRegex(RuntimeError, "unauthenticated endpoint"):
            await smoke_http(self.origin)

    async def test_stopped_api_reports_short_readiness_failure(self):
        # A just-restarted systemd worker may not be listening yet. The
        # preflight must give a helpful error after bounded retries, not a
        # raw aiohttp stack trace.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            missing_port = sock.getsockname()[1]
        with self.assertRaisesRegex(RuntimeError, "startup window"):
            await smoke_http(f"http://127.0.0.1:{missing_port}",
                             startup_retries=1)

    def test_untrusted_network_origins_refused(self):
        for value, public in (
            ("https://example.org", False),
            ("http://example.org", False),
            ("http://127.0.0.1:8099", True),
            ("https://example.org/path", True),
            ("https://user:pass@example.org", True),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                safe_origin(value, public=public)


if __name__ == "__main__":
    unittest.main()
