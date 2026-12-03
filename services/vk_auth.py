"""Verify VK Mini Apps signed launch parameters; no network or database access.

Never accept unsigned identities. Public error codes are deliberately coarse and
do not reveal the supplied signature, secure key, query string or VK user ID.
"""
import base64
import hashlib
import hmac
from urllib.parse import parse_qsl, urlencode


class VKAuthError(ValueError):
    """VK login error with a safe, non-sensitive client-facing reason."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _parameters(query: str):
    if not isinstance(query, str) or not query or len(query) > 16384:
        raise VKAuthError("vk_launch_invalid")
    try:
        pairs = parse_qsl(query.removeprefix("?"), keep_blank_values=True, max_num_fields=100)
    except ValueError:
        raise VKAuthError("vk_launch_invalid") from None
    params = dict(pairs)
    if len(params) != len(pairs):
        raise VKAuthError("vk_launch_invalid")
    return pairs, params


def verify_vk_launch(query: str, secret: str, app_id: int) -> int:
    if not secret:
        raise VKAuthError("vk_launch_invalid")
    pairs, params = _parameters(query)
    signed = sorted((k, v) for k, v in pairs if k.startswith("vk_"))
    if not signed or not params.get("sign"):
        raise VKAuthError("vk_launch_invalid")
    digest = hmac.new(secret.encode(), urlencode(signed).encode(), hashlib.sha256).digest()
    expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    signature = params["sign"]
    if not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise VKAuthError("vk_signature_invalid")
    if params.get("vk_app_id") != str(app_id):
        raise VKAuthError("vk_app_mismatch")
    user_id = params.get("vk_user_id", "")
    if not user_id.isascii() or not user_id.isdecimal() or len(user_id) > 19:
        raise VKAuthError("vk_launch_invalid")
    uid = int(user_id)
    if not 0 < uid < 2**63:
        raise VKAuthError("vk_launch_invalid")
    return uid


def verify_vk_session(
    query: str, secret: str, app_id: int, *,
    now: int | None = None, max_age: int = 300
) -> tuple[int, str, int]:
    import time
    uid = verify_vk_launch(query, secret, app_id)
    params = _parameters(query)[1]
    timestamp = params.get("vk_ts", "")
    if not timestamp or not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 12:
        raise VKAuthError("vk_timestamp_missing")
    ts = int(timestamp)
    current = int(time.time()) if now is None else now
    if max_age <= 0:
        raise VKAuthError("vk_launch_invalid")
    # Small client/server clock skew is not a reason to block real VK users.
    # The timestamp remains signed, and the five-minute TTL stays enforced.
    if ts > current + 30:
        raise VKAuthError("vk_clock_skew")
    if current - ts >= max_age:
        raise VKAuthError("vk_launch_expired")
    return uid, params["sign"], ts + max_age
