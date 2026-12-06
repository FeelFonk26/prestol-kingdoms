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


if __name__ == "__main__":
    unittest.main()
