import base64
import hashlib
import hmac
import unittest
from urllib.parse import urlencode

from services.vk_auth import verify_vk_launch, verify_vk_session, VKAuthError


def signed_query(**changes):
    params = {"vk_app_id": "54935736", "vk_user_id": "123", "vk_language": "ru"}
    params.update(changes)
    data = urlencode(sorted(params.items()))
    signature = base64.urlsafe_b64encode(
        hmac.new(b"test-secret", data.encode(), hashlib.sha256).digest()
    ).decode().rstrip("=")
    return data + "&sign=" + signature


class VKAuthTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(verify_vk_launch(signed_query(), "test-secret", 54935736), 123)

    def test_tampering(self):
        with self.assertRaises(ValueError):
            verify_vk_launch(signed_query().replace("123", "456"), "test-secret", 54935736)

    def test_wrong_app(self):
        with self.assertRaises(ValueError):
            verify_vk_launch(signed_query(), "test-secret", 1)

    def test_duplicate(self):
        with self.assertRaises(ValueError):
            verify_vk_launch(signed_query() + "&vk_user_id=123", "test-secret", 54935736)

    def test_invalid_user(self):
        for uid in ("0", "-1", "abc", "9223372036854775808"):
            with self.subTest(uid=uid), self.assertRaises(ValueError):
                verify_vk_launch(signed_query(vk_user_id=uid), "test-secret", 54935736)

    def test_missing_secret(self):
        with self.assertRaises(ValueError):
            verify_vk_launch(signed_query(), "", 54935736)

    def test_missing_signature(self):
        with self.assertRaises(ValueError):
            verify_vk_launch("vk_app_id=54935736&vk_user_id=123", "test-secret", 54935736)

    def test_session_succeeds_with_signed_timestamp(self):
        query = signed_query(vk_ts="1796300000")
        user_id, fingerprint, deadline = verify_vk_session(
            query, "test-secret", 54935736, now=1796300010
        )
        self.assertEqual(user_id, 123)
        self.assertTrue(fingerprint)
        self.assertEqual(deadline, 1796300300)

    def test_session_gives_safe_reason_when_timestamp_is_absent(self):
        with self.assertRaises(VKAuthError) as context:
            verify_vk_session(signed_query(), "test-secret", 54935736)
        self.assertEqual(context.exception.code, "vk_timestamp_missing")

    def test_session_gives_safe_reason_for_expired_launch(self):
        with self.assertRaises(VKAuthError) as context:
            verify_vk_session(
                signed_query(vk_ts="1796300000"),
                "test-secret", 54935736, now=1796300301
            )
        self.assertEqual(context.exception.code, "vk_launch_expired")

    def test_signed_future_timestamp_allows_minor_clock_skew_only(self):
        query = signed_query(vk_ts="1796300020")
        self.assertEqual(
            verify_vk_session(query, "test-secret", 54935736,
                              now=1796300000)[0], 123
        )
        with self.assertRaises(VKAuthError) as context:
            verify_vk_session(query, "test-secret", 54935736,
                              now=1796299980)
        self.assertEqual(context.exception.code, "vk_clock_skew")

    def test_wrong_secure_key_is_not_treated_as_an_expired_launch(self):
        with self.assertRaises(VKAuthError) as context:
            verify_vk_session(
                signed_query(vk_ts="1796300000"),
                "wrong-key", 54935736, now=1796300000
            )
        self.assertEqual(context.exception.code, "vk_signature_invalid")

    def test_unsigned_or_tampered_launch_still_fails_closed(self):
        with self.assertRaises(VKAuthError):
            verify_vk_session(
                "vk_ts=1796300000&vk_user_id=123&vk_app_id=54935736",
                "test-secret", 54935736, now=1796300000
            )
