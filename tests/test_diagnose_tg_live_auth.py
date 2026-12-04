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
