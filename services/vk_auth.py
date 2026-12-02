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


def verify_vk_session(query: str, secret: str, app_id: int, *, now: int | None = None, max_age: int = 300) -> tuple[int, str, int]:
    import time
    uid = verify_vk_launch(query, secret, app_id)
    params = dict(parse_qsl(query.removeprefix("?"), keep_blank_values=True, max_num_fields=100))
    timestamp = params.get("vk_ts", "")
    if not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 12:
        raise ValueError("Missing or invalid signed timestamp")
    ts = int(timestamp)
    current = int(time.time()) if now is None else now
    if max_age <= 0 or ts > current or current - ts >= max_age:
        raise ValueError("Expired launch data")
    return uid, params["sign"], ts + max_age
