"""Telegram Mini App initData verification."""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl


class TelegramLaunchError(ValueError):
    """A safe, non-secret reason for a rejected Telegram Mini App launch."""

    def __init__(self, code: str):
        self.code = code
        super().__init__("Telegram launch rejected")


def verify_telegram_launch(query: str, bot_token: str, *, now: int | None = None, max_age: int = 300) -> tuple[int, str, int]:
    if not bot_token or not query or len(query) > 16384 or max_age <= 0:
        raise TelegramLaunchError("telegram_launch_invalid")
    pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=100)
    params = dict(pairs)
    if len(params) != len(pairs):
        raise TelegramLaunchError("telegram_launch_invalid")
    signature = params.pop("hash", "")
    # Telegram also sends an Ed25519 'signature' for third-party validation.
    # Exclude it from the bot-token HMAC data-check-string.
    params.pop("signature", None)
    data = "\n".join(f"{key}={value}" for key, value in sorted(params.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
    if not signature.isascii() or not hmac.compare_digest(expected, signature):
        raise TelegramLaunchError("telegram_signature_invalid")
    try:
        timestamp = int(params["auth_date"])
        uid = json.loads(params["user"])["id"]
    except (KeyError, ValueError, TypeError) as exc:
        raise TelegramLaunchError("telegram_launch_invalid") from exc
    current = int(time.time()) if now is None else now
    if timestamp > current or current - timestamp >= max_age:
        raise TelegramLaunchError("telegram_launch_expired")
    if type(uid) is not int or not 0 < uid < 2**63:
        raise TelegramLaunchError("telegram_launch_invalid")
    return uid, signature, timestamp + max_age
