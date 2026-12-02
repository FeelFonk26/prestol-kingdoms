import base64
import hashlib
import hmac
import unittest
from urllib.parse import urlencode

from services.vk_auth import verify_vk_launch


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
