"""Safe diagnosis never reveals tokens or authenticates real players."""
import json
import unittest
from unittest.mock import patch, MagicMock
from services.telegram_auth import verify_telegram_launch
from scripts.diagnose_tg_live_auth import signed_probe, telegram_username

class LiveTelegramDiagnosticTests(unittest.TestCase):
    def test_probe_hmac_is_valid_and_uses_fake_user(self):
        body = signed_probe("1234:test-token")
        self.assertEqual(body["platform"], "telegram")
        self.assertNotIn("1234:test-token", json.dumps(body))
        uid, _, _ = verify_telegram_launch(body["initData"], "1234:test-token")
        self.assertEqual(uid, 9223372036854775806)

    def test_resume_probe_checks_20_minutes_and_rejects_25_hours(self):
        from urllib.parse import parse_qs
        now = 1_796_400_000
        with patch("scripts.diagnose_tg_live_auth.time.time", return_value=now):
            resumed = signed_probe("1234:test-token", age_seconds=20 * 60)
            slightly_future = signed_probe("1234:test-token", age_seconds=-120)
            far_future = signed_probe("1234:test-token", age_seconds=-360)
            expired = signed_probe("1234:test-token", age_seconds=25 * 60 * 60)
        self.assertEqual(
            parse_qs(resumed["initData"])["auth_date"][0], str(now - 1200)
        )
        self.assertEqual(
            verify_telegram_launch(resumed["initData"], "1234:test-token", now=now)[0],
            9223372036854775806,
        )
        self.assertEqual(
            verify_telegram_launch(slightly_future["initData"], "1234:test-token", now=now)[0],
            9223372036854775806,
        )
        with self.assertRaises(ValueError) as future_error:
            verify_telegram_launch(far_future["initData"], "1234:test-token", now=now)
        self.assertEqual(future_error.exception.code, "telegram_clock_skew")
        with self.assertRaises(ValueError) as expired_error:
            verify_telegram_launch(expired["initData"], "1234:test-token", now=now)
        self.assertEqual(expired_error.exception.code, "telegram_launch_expired")

    def test_getme_uses_only_expected_username(self):
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.__exit__.return_value = None
        reply.read.return_value = b'{"ok":true,"result":{"username":"PrestolKingdomsBot"}}'
        with patch("scripts.diagnose_tg_live_auth.urlopen", return_value=reply):
            valid, name = telegram_username("fake-bot-token")
        self.assertTrue(valid)
        self.assertEqual(name, "PrestolKingdomsBot")

    def test_getme_rejects_unrelated_bot(self):
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.__exit__.return_value = None
        reply.read.return_value = b'{"ok":true,"result":{"username":"SomeOtherBot"}}'
        with patch("scripts.diagnose_tg_live_auth.urlopen", return_value=reply):
            valid, name = telegram_username("fake-bot-token")
        self.assertFalse(valid)
        self.assertEqual(name, "SomeOtherBot")
