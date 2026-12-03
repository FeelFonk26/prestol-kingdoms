"""VK onboarding should never spam, echo messages, or create player records."""
import json
import unittest
from unittest.mock import AsyncMock, patch

from services import vk_bot


class VKBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_private_explicit_entry_commands(self):
        for message in (
            {"from_id": 123, "peer_id": 123, "text": "ordinary chat"},
            {"from_id": 123, "peer_id": 123, "text": ""},
            {"from_id": 123, "peer_id": 456, "text": "Начать"},
            {"from_id": 123, "peer_id": 123, "out": 1, "text": "Начать"},
            {"from_id": -123, "peer_id": -123, "text": "Начать"},
            {"from_id": "123", "peer_id": 123, "text": "Начать"},
        ):
            with self.subTest(message=message):
                with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
                    await vk_bot.handle_message(None, message)
                    call.assert_not_awaited()

    async def test_welcome_has_app_link_and_stable_deduplication(self):
        message = {"from_id": 123, "peer_id": 123, "id": 789,
                   "text": "Начать"}
        with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
            await vk_bot.handle_message(None, message)
            await vk_bot.handle_message(None, message)
            self.assertEqual(call.await_count, 2)
            args = call.await_args_list
            self.assertEqual(args[0].args[1], "messages.send")
            self.assertEqual(args[0].kwargs["random_id"], args[1].kwargs["random_id"])
            keyboard = json.loads(args[0].kwargs["keyboard"])
            self.assertEqual(keyboard["buttons"][0][0]["action"]["link"],
                             f"https://vk.com/app{vk_bot.settings.VK_APP_ID}")
            self.assertEqual(args[0].kwargs["peer_id"], 123)
            self.assertEqual(vk_bot.reply_random_id(123, message),
                             vk_bot.reply_random_id(123, message))
            self.assertNotEqual(vk_bot.reply_random_id(123, message),
                                vk_bot.reply_random_id(123, {**message, "id": 790}))

    async def test_supported_commands(self):
        for command in ("/start", "start", "начать", "играть", "меню", "/help"):
            with self.subTest(command=command):
                with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
                    await vk_bot.handle_message(None, {
                        "from_id": 123, "peer_id": 123, "text": command})
                    call.assert_awaited_once()
