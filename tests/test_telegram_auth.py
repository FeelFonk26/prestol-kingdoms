import hashlib
import hmac
import json
import unittest
from urllib.parse import urlencode

from services.telegram_auth import (
    verify_telegram_launch, TelegramLaunchError,
    DEFAULT_LAUNCH_MAX_AGE_SECONDS, DEFAULT_FUTURE_SKEW_SECONDS,
)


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

    def test_future_signed_launch_allows_small_server_clock_skew(self):
        # Android may launch with a fresh Telegram timestamp slightly ahead of
        # the API host. That is NOT a 24-hour-old signed credential.
        for lead in (1, 30, 120, DEFAULT_FUTURE_SKEW_SECONDS):
            with self.subTest(lead=lead):
                uid, _, expiry = verify_telegram_launch(
                    launch(timestamp=1000), "test-token", now=1000 - lead
                )
                self.assertEqual(uid, 123)
                self.assertEqual(expiry, 1000 + DEFAULT_LAUNCH_MAX_AGE_SECONDS)

    def test_future_signed_launch_beyond_grace_is_clock_skew_not_expiry(self):
        with self.assertRaises(TelegramLaunchError) as caught:
            verify_telegram_launch(
                launch(timestamp=1000), "test-token",
                now=1000 - DEFAULT_FUTURE_SKEW_SECONDS - 1,
            )
        self.assertEqual(caught.exception.code, "telegram_clock_skew")

    def test_small_future_skew_does_not_bypass_hmac_validation(self):
        with self.assertRaises(TelegramLaunchError) as caught:
            verify_telegram_launch(launch(timestamp=1000), "wrong", now=999)
        self.assertEqual(caught.exception.code, "telegram_signature_invalid")

    def test_future_skew_does_not_extend_expired_launch(self):
        with self.assertRaises(TelegramLaunchError) as caught:
            verify_telegram_launch(
                launch(timestamp=1000), "test-token",
                now=1000 + DEFAULT_LAUNCH_MAX_AGE_SECONDS,
            )
        self.assertEqual(caught.exception.code, "telegram_launch_expired")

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
