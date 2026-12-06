"""Post-link chat UX: both platforms get a real persistent main menu."""
import json
import os
import time
import hmac
import hashlib
from urllib.parse import urlencode
from datetime import datetime
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("BOT_TOKEN", "test-token")

from aiogram.types import Message, Chat, User as TelegramUser
from core.config import settings
from keyboards.platform_reply import ready_reply_keyboard
from services.chat_onboarding import EntryState
from services import vk_bot
from handlers import onboarding
from services.telegram_auth import TelegramLaunchError, verify_telegram_launch


class LinkedMenuTests(unittest.IsolatedAsyncioTestCase):
    def test_vk_ready_keyboard_persistent_not_inline(self):
        body, raw = vk_bot._menu(EntryState("ready", "Владимир", "account-1"))
        markup = json.loads(raw)
        self.assertFalse(markup["inline"])
        self.assertFalse(markup["one_time"])
        self.assertIn("Главное меню", body)
        labels = [item["action"]["label"] for row in markup["buttons"] for item in row]
        self.assertIn(vk_bot.VK_PROFILE, labels)
        self.assertIn(vk_bot.VK_MARKET, labels)
        self.assertIn(vk_bot.VK_LINK_TG, labels)
        self.assertIn(vk_bot.VK_VIP, labels)
        self.assertIn(vk_bot.VK_RECHARGE, labels)
        self.assertIn(vk_bot.VK_MENU, labels)
        self.assertIn("🎮 Играть", labels)
        self.assertNotIn("🎮 Продолжить игру", labels)
        self.assertEqual([len(row) for row in markup["buttons"]], [1, 3, 3, 3, 1])
        self.assertEqual([button["action"]["label"] for button in markup["buttons"][1]],
                         [vk_bot.VK_PROFILE, vk_bot.VK_CASTLE, vk_bot.VK_ARMY])
        self.assertEqual([button["action"]["label"] for button in markup["buttons"][2]],
                         [vk_bot.VK_MARKET, vk_bot.VK_DAILY, vk_bot.VK_VIP])
        self.assertEqual([button["action"]["label"] for button in markup["buttons"][3]],
                         [vk_bot.VK_RECHARGE, vk_bot.VK_TOP, vk_bot.VK_LINK_TG])
        self.assertEqual(markup["buttons"][0][0]["action"]["type"], "open_link")
        self.assertNotIn("color", markup["buttons"][0][0],
                             "VK rejects color on open_link; preserve direct app launch")
        self.assertEqual(markup["buttons"][4][0]["action"]["label"], vk_bot.VK_MENU)
        # Temporary confirmation prompts may still use inline buttons.
        self.assertTrue(json.loads(vk_bot._keyboard(vk_bot._text_button("Да")))["inline"])

    def test_telegram_menu_is_real_reply_keyboard_not_inline(self):
        menu = ready_reply_keyboard()
        self.assertFalse(menu.is_persistent)
        self.assertTrue(menu.one_time_keyboard)
        self.assertTrue(menu.resize_keyboard)
        self.assertIsNone(menu.keyboard[0][0].web_app)
        # Plain chat button is intentional: reply-keyboard web_app has no signed initData.
        self.assertEqual([len(row) for row in menu.keyboard], [1, 3, 3, 3, 1])
        self.assertEqual([b.text for b in menu.keyboard[1]],
                         ["👤 Профиль", "🏰 Замок", "⚔️ Армия"])
        self.assertEqual([b.text for b in menu.keyboard[2]],
                         ["🏪 Рынок", "🎁 Награда", "👑 VIP"])
        self.assertEqual([b.text for b in menu.keyboard[3]],
                         ["📯 Рога", "🏆 Рейтинг", "🔗 Привязка"])
        buttons = [b.text for row in menu.keyboard for b in row]
        self.assertIn("🔗 Привязка", buttons)
        self.assertIn("🎮 Играть", buttons)
        self.assertIn("👑 VIP", buttons)
        self.assertIn("📯 Рога", buttons)
        self.assertIn("🏠 Главное меню", buttons)
        self.assertNotIn("📩 Запросы привязки", buttons)

    async def test_play_chat_button_sends_inline_signed_web_app(self):
        """Authenticated launch must be an InlineKeyboardButton, never ReplyKeyboardButton.web_app."""
        msg = Message(
            message_id=10, date=datetime.utcnow(), text="👑 Играть",
            chat=Chat(id=123, type="private"),
            from_user=TelegramUser(id=123, is_bot=False, first_name="Игрок"),
        )
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal"), \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("ready", "Князь", "account-id")
            await onboarding.shared_menu_message(msg)
        answer.assert_awaited_once()
        markup = answer.await_args.kwargs["reply_markup"]
        button = markup.inline_keyboard[0][0]
        self.assertEqual(button.web_app.url, settings.MINI_APP_URL)
        self.assertNotIn("keyboard", markup.model_dump(exclude_none=True))
        self.assertIn("Открыть игру", answer.await_args.args[0])

    async def test_unregistered_player_cannot_open_game_via_play_text(self):
        msg = Message(
            message_id=11, date=datetime.utcnow(), text="👑 Играть",
            chat=Chat(id=123, type="private"),
            from_user=TelegramUser(id=123, is_bot=False, first_name="Игрок"),
        )
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal"), \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch("handlers.onboarding.send_entry", new_callable=AsyncMock) as entry, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("new")
            await onboarding.shared_menu_message(msg)
        entry.assert_awaited_once_with(msg)
        answer.assert_not_awaited()

    async def test_vk_approval_sends_telegram_target_real_menu(self):
        reply = MagicMock()
        reply.raise_for_status = MagicMock()
        reply.json = AsyncMock(return_value={"ok": True})
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=reply)
        context.__aexit__ = AsyncMock(return_value=None)
        http = MagicMock()
        http.post.return_value = context
        with patch.object(vk_bot.settings, "BOT_TOKEN", "test-token"):
            await vk_bot.notify_telegram_linked(http, 12345, "Князь")
        payload = http.post.call_args.kwargs["json"]
        self.assertEqual(payload["chat_id"], 12345)
        self.assertIn("Аккаунты Telegram", payload["text"])
        self.assertEqual(payload["reply_markup"]["keyboard"][0][0]["text"], "🎮 Играть")
        self.assertNotIn("web_app", payload["reply_markup"]["keyboard"][0][0])
        self.assertNotIn("inline_keyboard", payload["reply_markup"])

    async def test_telegram_approval_sends_vk_target_persistent_menu(self):
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=object())
        session.__aexit__ = AsyncMock(return_value=None)
        with patch.object(onboarding.settings, "VK_COMMUNITY_TOKEN", "test-vk-token"), \
             patch("handlers.onboarding.aiohttp.ClientSession", return_value=session), \
             patch("handlers.onboarding.vk_call", new_callable=AsyncMock) as send:
            await onboarding.notify_vk_linked(45678, EntryState("ready", "Князь", "account-2"))
        args = send.await_args.kwargs
        self.assertEqual(args["peer_id"], 45678)
        self.assertIn("Telegram и ВКонтакте связаны", args["message"])
        self.assertFalse(json.loads(args["keyboard"])["inline"])

    def test_telegram_launch_with_third_party_signature_is_valid(self):
        """Telegram now sends both hash and Ed25519 signature in initData."""
        token = "test-token"
        ts = int(time.time())
        fields = {"auth_date": str(ts), "user": json.dumps({"id": 12345})}
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        signed = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        init_data = urlencode({**fields, "hash": signed, "signature": "some-ed25519-proof"})
        uid, signature, expires = verify_telegram_launch(init_data, token, now=ts)
        self.assertEqual((uid, signature, expires), (12345, signed, ts + 24 * 60 * 60))
        tampered = init_data.replace("12345", "12346")
        with self.assertRaises(TelegramLaunchError):
            verify_telegram_launch(tampered, token, now=ts)

    def test_bot_hmac_includes_ed25519_signature_field(self):
        # Telegram docs specify only the 'hash' key is excluded for HMAC.
        token = "test-token"
        ts = int(time.time())
        fields = {
            "auth_date": str(ts),
            "user": json.dumps({"id": 23456}),
            "signature": "present-but-not-validated-as-ed25519",
            "query_id": "AA_test_query",
        }
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        signed = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        payload = urlencode({**fields, "hash": signed})
        self.assertEqual(verify_telegram_launch(payload, token, now=ts)[0], 23456)
        with self.assertRaises(TelegramLaunchError):
            verify_telegram_launch(payload.replace("23456", "23457"), token, now=ts)
        with self.assertRaises(TelegramLaunchError):
            verify_telegram_launch(payload, "another-bot-token", now=ts)

    def test_bot_hmac_legacy_payload_without_ed25519_field_also_valid(self):
        token = "test-token"
        ts = int(time.time())
        fields = {"auth_date": str(ts), "user": json.dumps({"id": 34567})}
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        digest = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        payload = urlencode({**fields, "hash": digest})
        self.assertEqual(verify_telegram_launch(payload, token, now=ts)[0], 34567)

    def test_resumed_telegram_webview_remains_valid_for_one_day(self):
        """The bug on Android was a valid Telegram launch older than 5 minutes."""
        token = "test-token"
        launch = 1796400000
        fields = {"auth_date": str(launch), "user": json.dumps({"id": 12345})}
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        payload = urlencode(fields)

        # Reopening an existing Telegram WebView after 20 minutes is legitimate.
        uid, _, expires = verify_telegram_launch(payload, token, now=launch + 20 * 60)
        self.assertEqual(uid, 12345)
        self.assertEqual(expires, launch + 24 * 60 * 60)

        # A real time bound remains enforced.
        with self.assertRaises(TelegramLaunchError) as result:
            verify_telegram_launch(payload, token, now=launch + 24 * 60 * 60)
        self.assertEqual(result.exception.code, "telegram_launch_expired")
        with self.assertRaises(TelegramLaunchError) as result:
            verify_telegram_launch(payload, "wrong-bot-token", now=launch + 20 * 60)
        self.assertEqual(result.exception.code, "telegram_signature_invalid")

        # Callers can opt into a tighter window for elevated security.
        with self.assertRaises(TelegramLaunchError):
            verify_telegram_launch(payload, token, now=launch + 301, max_age=300)

    def test_bad_telegram_launch_has_diagnostic_without_leaking_auth(self):
        with self.assertRaises(TelegramLaunchError) as result:
            verify_telegram_launch("auth_date=1700000000&hash=bad", "not-real-token")
        self.assertEqual(result.exception.code, "telegram_signature_invalid")
        self.assertNotIn("not-real-token", str(result.exception))


if __name__ == "__main__":
    unittest.main()
