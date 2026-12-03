"""Landing in a bot must not steal an identity from a VK-first player."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch

from aiogram.types import Message, User as TelegramUser, Chat
from core.config import settings
from handlers.start import cmd_start, cmd_help
from handlers.onboarding import keyboard, welcome
from services.chat_onboarding import EntryState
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

    async def test_start_renders_registration_choices_without_character(self):
        event = message("/start")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal") as sessions, \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("new")
            await cmd_start(event, None)
        answer.assert_awaited_once()
        self.assertIn("ПРЕСТОЛ", answer.await_args.args[0])
        buttons = answer.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(buttons[0][0].callback_data, "onb:create")
        self.assertEqual(buttons[1][0].callback_data, "onb:existing")
        self.assertFalse(any(b.web_app for row in buttons for b in row))
        lookup.assert_awaited_once()

    async def test_existing_player_goes_straight_to_game(self):
        event = message("/start")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal"), \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("ready", "Воин", "account-1")
            await cmd_start(event, None)
        self.assertIn("С возвращением", answer.await_args.args[0])
        btn = answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(btn.web_app.url, settings.MINI_APP_URL)
        self.assertEqual(
            answer.await_args.kwargs["reply_markup"].inline_keyboard[1][0].callback_data,
            "onb:issue"
        )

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
             patch.object(auth_check, "entry_state", new_callable=AsyncMock) as shared:
            legacy.return_value = object()
            result = await auth_check.AuthAndDatabaseMiddleware()(callback, event, {})
            self.assertEqual(result, "handled")
            self.assertEqual(legacy.await_count, 1)
            self.assertEqual(legacy.await_args.kwargs["telegram_id"], 123)
            shared.assert_not_awaited()
            sessions.assert_called_once()
