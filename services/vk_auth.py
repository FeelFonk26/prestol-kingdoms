"""Verify VK Mini Apps signed launch parameters; no network or database access."""
import base64
import hashlib
import hmac
from urllib.parse import parse_qsl, urlencode


def verify_vk_launch(query: str, secret: str, app_id: int) -> int:
    if not secret or not query or len(query) > 16384:
        raise ValueError("Invalid launch parameters")
    pairs = parse_qsl(query.removeprefix("?"), keep_blank_values=True, max_num_fields=100)
    params = dict(pairs)
    if len(params) != len(pairs):
        raise ValueError("Duplicate launch parameters")
    signed = sorted((k, v) for k, v in pairs if k.startswith("vk_"))
    digest = hmac.new(secret.encode(), urlencode(signed).encode(), hashlib.sha256).digest()
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    signature = params.get("sign", "")
    if not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise ValueError("Invalid signature")
    if params.get("vk_app_id") != str(app_id):
        raise ValueError("Wrong application")
    user_id = params.get("vk_user_id", "")
    if not user_id.isascii() or not user_id.isdecimal() or len(user_id) > 19:
        raise ValueError("Invalid user ID")
    uid = int(user_id)
    if not 0 < uid < 2**63:
        raise ValueError("Invalid user ID")
    return uid
