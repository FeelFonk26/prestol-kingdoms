"""Landing in a bot must not steal an identity from a VK-first player."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from aiogram.types import Message, User as TelegramUser, Chat
from core.config import settings
from handlers.start import cmd_start, cmd_help
from middlewares import auth_check


def message(text):
    return Message(
        message_id=1, date=datetime.utcnow(), text=text,
        chat=Chat(id=123, type="private"),
        from_user=TelegramUser(id=123, is_bot=False, first_name="Игрок"),
    )


class TelegramOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_launch_commands_do_not_create_player(self):
        for command in ("/start", "/start payload", "/help"):
            with self.subTest(command=command):
                event = message(command)
                callback = AsyncMock(return_value="handled")
                with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
                     patch.object(auth_check, "AsyncSessionLocal") as sessions:
                    data = {}
                    result = await auth_check.AuthAndDatabaseMiddleware()(callback, event, data)
                    self.assertEqual(result, "handled")
                    self.assertIsNone(data["current_user"])
                    sessions.assert_not_called()
                    callback.assert_awaited_once()

    async def test_start_renders_web_app_button_without_existing_user(self):
        event = message("/start")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            await cmd_start(event, None)
        answer.assert_awaited_once()
        arguments = answer.await_args
        self.assertIn("ПРЕСТОЛ", arguments.args[0])
        self.assertEqual(arguments.kwargs["parse_mode"], "HTML")
        button = arguments.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.web_app.url, settings.MINI_APP_URL)

    async def test_help_requires_no_existing_character(self):
        event = message("/help")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            await cmd_help(event)
        answer.assert_awaited_once()
        self.assertIn("ПРЕСТОЛ", answer.await_args.args[0])

    async def test_disabled_platform_mode_uses_existing_legacy_user_path(self):
        event = message("/start")
        callback = AsyncMock(return_value="handled")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", False), \
             patch.object(auth_check, "AsyncSessionLocal") as sessions, \
             patch.object(auth_check, "get_or_create_user", new_callable=AsyncMock) as legacy, \
             patch.object(auth_check, "resolve_account", new_callable=AsyncMock) as shared:
            legacy.return_value = object()
            result = await auth_check.AuthAndDatabaseMiddleware()(callback, event, {})
            self.assertEqual(result, "handled")
            self.assertEqual(legacy.await_count, 1)
            self.assertEqual(legacy.await_args.kwargs["telegram_id"], 123)
            shared.assert_not_awaited()
            sessions.assert_called_once()
