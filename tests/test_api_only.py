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
