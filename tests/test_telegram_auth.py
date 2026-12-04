import hashlib
import hmac
import json
import unittest
from urllib.parse import urlencode

from services.telegram_auth import verify_telegram_launch, DEFAULT_LAUNCH_MAX_AGE_SECONDS


def launch(timestamp=1000, uid=123):
    fields = {"auth_date": str(timestamp), "user": json.dumps({"id": uid})}
    data = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    key = hmac.new(b"WebAppData", b"test-token", hashlib.sha256).digest()
    fields["hash"] = hmac.new(key, data.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class TelegramAuthTests(unittest.TestCase):
    def test_valid(self):
        uid, signature, expiry = verify_telegram_launch(launch(), "test-token", now=1001)
        self.assertEqual((uid, expiry), (123, 1000 + DEFAULT_LAUNCH_MAX_AGE_SECONDS))
        self.assertEqual(len(signature), 64)

    def test_expired(self):
        with self.assertRaises(ValueError):
            verify_telegram_launch(launch(), "test-token", now=1000 + DEFAULT_LAUNCH_MAX_AGE_SECONDS)

    def test_future(self):
        with self.assertRaises(ValueError):
            verify_telegram_launch(launch(), "test-token", now=999)

    def test_wrong_secret(self):
        with self.assertRaises(ValueError):
            verify_telegram_launch(launch(), "wrong", now=1001)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            verify_telegram_launch(launch()+"&auth_date=1000", "test-token", now=1001)

    def test_invalid_id(self):
        for uid in (0, -1, True, "123"):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                verify_telegram_launch(launch(uid=uid), "test-token", now=1001)
