"""Regression tests for Russian Telegram shield expiry notifications."""
import os
import unittest

os.environ.setdefault("BOT_TOKEN", "test-token")

from services.shield_notifier import (
    format_shield_alert, get_shield_alert_keyboard,
)


class RussianShieldNotificationTests(unittest.TestCase):
    def test_all_four_expiry_windows_are_in_russian(self):
        for threshold, heading in (
            ("6h", "осталось 6 часов"),
            ("2h", "осталось 2 часа"),
            ("30m", "осталось 30 минут"),
            ("5m", "осталось 5 минут"),
        ):
            with self.subTest(threshold=threshold):
                message = format_shield_alert(threshold, "FeelFonk", 1050)
                self.assertIn(heading, message)
                self.assertIn("FeelFonk", message)
                self.assertNotIn("Emperor", message)
                self.assertNotIn("Citadel", message)
                self.assertNotIn("Shield", message)
                self.assertNotIn("Renew", message)
        self.assertIn("1 050", format_shield_alert("30m", "FeelFonk", 1050))
        self.assertIn("1 050", format_shield_alert("5m", "FeelFonk", 1050))

    def test_name_is_html_escaped_and_not_interpreted_as_markup(self):
        message = format_shield_alert("6h", "<Admin & Co>", 10)
        self.assertIn("&lt;Admin &amp; Co&gt;", message)
        self.assertNotIn("<Admin & Co>", message)

    def test_expired_threshold_not_accepted(self):
        with self.assertRaises(ValueError):
            format_shield_alert("24h", "FeelFonk", 100)

    def test_all_alert_buttons_are_localized_and_keep_destinations(self):
        markup = get_shield_alert_keyboard()
        self.assertEqual(len(markup.inline_keyboard), 2)
        first = markup.inline_keyboard[0]
        self.assertEqual(first[0].callback_data, "base_shield")
        self.assertEqual(first[1].callback_data, "view_base")
        self.assertIn("Продлить щит", first[0].text)
        self.assertIn("Крепость", first[1].text)
        play = markup.inline_keyboard[1][0]
        self.assertIn("Открыть крепость", play.text)
        self.assertIsNotNone(play.web_app)
        self.assertIsNone(play.callback_data)


class DurableShieldAlertTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from core.database import Base
        from database.models import user, base, army, market, battle, group, platform_identity
        from services.chat_onboarding import create_from_chat
        from datetime import datetime, timedelta
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 12345)
            player_base = await db.get(base.UserBase, 12345)
            player_base.shield_until = datetime.utcnow() + timedelta(hours=6, seconds=-20)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_same_expiry_only_alerts_once_across_fresh_monitor_calls(self):
        from unittest.mock import AsyncMock, patch
        from services import shield_notifier as notifier
        from database.models.platform_identity import GameplayReceipt
        from sqlalchemy import select, func
        bot = AsyncMock()
        with patch.object(notifier, "AsyncSessionLocal", self.sessions):
            await notifier.check_and_send_shield_alerts(bot)
            bot.send_message.assert_awaited_once()
            self.assertIn("6 часов", bot.send_message.await_args.kwargs["text"])
            self.assertEqual(bot.send_message.await_args.kwargs["chat_id"], 12345)
            self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "HTML")
            # Process restart cannot clear the DB claim.
            await notifier.check_and_send_shield_alerts(bot)
            bot.send_message.assert_awaited_once()
        async with self.sessions() as db:
            count = (await db.execute(select(func.count()).select_from(GameplayReceipt))).scalar_one()
            self.assertEqual(count, 1)

    async def test_existing_expiry_outside_threshold_window_does_not_replay(self):
        from unittest.mock import AsyncMock, patch
        from services import shield_notifier as notifier
        from database.models import UserBase
        from datetime import datetime, timedelta
        async with self.sessions() as db, db.begin():
            base = await db.get(UserBase, 12345)
            base.shield_until = datetime.utcnow() + timedelta(hours=5)
        bot = AsyncMock()
        with patch.object(notifier, "AsyncSessionLocal", self.sessions):
            await notifier.check_and_send_shield_alerts(bot)
        bot.send_message.assert_not_awaited()

    async def test_vk_only_character_never_gets_telegram_alert(self):
        from unittest.mock import AsyncMock, patch
        from services import shield_notifier as notifier
        from services.chat_onboarding import create_from_chat
        from database.models import UserBase
        from datetime import datetime, timedelta
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "vk", 666)
            vk_base = await db.get(UserBase, -666)
            vk_base.shield_until = datetime.utcnow() + timedelta(hours=6, seconds=-20)
        bot = AsyncMock()
        with patch.object(notifier, "AsyncSessionLocal", self.sessions):
            await notifier.check_and_send_shield_alerts(bot)
        bot.send_message.assert_awaited_once()
        self.assertEqual(bot.send_message.await_args.kwargs["chat_id"], 12345)


if __name__ == "__main__":
    unittest.main()
