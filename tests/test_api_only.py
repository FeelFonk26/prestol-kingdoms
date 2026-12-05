"""The staging API must never start another Telegram/VK polling worker."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import main


class BotOnlyModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_only_worker_never_binds_an_http_port(self):
        with patch.object(main.settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(main.settings, "BOT_ONLY", True), \
             patch.object(main.settings, "PORT", 0), \
             patch.object(main.web, "AppRunner") as runner, \
             patch.object(main.web, "TCPSite") as site:
            self.assertIsNone(await main.start_render_health_server())
            runner.assert_not_called()
            site.assert_not_called()


class ProductionWorldSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_production_checks_world_and_schema_before_any_ddl_or_http(self):
        calls = []
        async def connection_check(*args):
            calls.append("world")
        async def schema_check(*args):
            calls.append("schema")
        async def no_http(*args):
            calls.append("http")
            raise RuntimeError("test-stopped-before-serving")
        with patch.object(main.settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(main.settings, "ENVIRONMENT", "production"), \
             patch.object(main.settings, "API_ONLY", True), \
             patch.object(main.settings, "BOT_ONLY", False), \
             patch.object(main.settings, "EXPECTED_WORLD_ID",
                          "b738d752-0482-46c1-ade0-52d4a5cced6b"), \
             patch("services.deployment_checks.validate_deployment"), \
             patch("services.deployment_checks.validate_world_connection",
                   side_effect=connection_check), \
             patch("services.deployment_checks.validate_world_schema",
                   side_effect=schema_check), \
             patch.object(main, "init_db", new_callable=AsyncMock) as init, \
             patch.object(main, "start_render_health_server",
                          side_effect=no_http), \
             patch.object(main, "Bot") as bot:
            with self.assertRaisesRegex(RuntimeError, "test-stopped"):
                await main.main()
        self.assertEqual(calls, ["world", "schema", "http"])
        init.assert_not_awaited()
        bot.assert_not_called()

    async def test_refused_wrong_world_never_runs_schema_or_init(self):
        with patch.object(main.settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(main.settings, "ENVIRONMENT", "production"), \
             patch.object(main.settings, "API_ONLY", True), \
             patch.object(main.settings, "BOT_ONLY", False), \
             patch("services.deployment_checks.validate_deployment"), \
             patch("services.deployment_checks.validate_world_connection",
                   side_effect=RuntimeError("not approved")), \
             patch("services.deployment_checks.validate_world_schema") as schema, \
             patch.object(main, "init_db", new_callable=AsyncMock) as init, \
             patch.object(main, "start_render_health_server", new_callable=AsyncMock) as serve:
            with self.assertRaisesRegex(RuntimeError, "not approved"):
                await main.main()
        init.assert_not_awaited()
        serve.assert_not_awaited()
        schema.assert_not_called()


class LegacyHealthCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_api_health_route_has_same_json_contract(self):
        import json
        with patch.object(main.settings, "ENABLE_PLATFORM_AUTH", False), \
             patch.object(main.settings, "PORT", 8099), \
             patch.object(main.web, "TCPSite") as site:
            site.return_value.start = AsyncMock()
            runner = await main.start_render_health_server()
            app = runner.app
            paths = {route.resource.canonical: route for route in app.router.routes()
                     if route.method == "GET"}
            self.assertIn("/api/health", paths)
            response = await paths["/api/health"].handler(None)
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.body), {
                "status": "ok", "service": "prestol-api"
            })
            await runner.cleanup()


class APIOnlyModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_pilot_starts_http_only_and_cleans_up(self):
        runner = MagicMock()
        runner.cleanup = AsyncMock()
        fake_event = MagicMock()
        fake_event.wait = AsyncMock()
        with patch.object(main.settings, "API_ONLY", True), \
             patch.object(main.settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(main, "validate_deployment", create=True) as ignored, \
             patch("services.deployment_checks.validate_deployment") as validate, \
             patch.object(main, "init_db", new_callable=AsyncMock) as init, \
             patch.object(main, "start_render_health_server", new_callable=AsyncMock) as serve, \
             patch.object(main.asyncio, "Event", return_value=fake_event), \
             patch.object(main, "Bot") as bot, \
             patch("services.vk_bot.run_vk_bot", new_callable=AsyncMock) as vk:
            serve.return_value = runner
            await main.main()
            validate.assert_called_once()
            init.assert_awaited_once()
            serve.assert_awaited_once()
            fake_event.wait.assert_awaited_once()
            runner.cleanup.assert_awaited_once()
            bot.assert_not_called()
            vk.assert_not_awaited()
