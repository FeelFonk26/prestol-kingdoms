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


# Telegram WebViews can retain signed initData while users switch between chats
# or resume a Mini App. Five minutes was too short for a real session.
# HMAC is still mandatory, with a bounded maximum age of one day.
DEFAULT_LAUNCH_MAX_AGE_SECONDS = 24 * 60 * 60
# Telegram and the API host may differ slightly in time. Never use this grace
# period to extend the 24-hour expiry, and require a valid bot-token HMAC first.
DEFAULT_FUTURE_SKEW_SECONDS = 5 * 60


def verify_telegram_launch(query: str, bot_token: str, *, now: int | None = None, max_age: int = DEFAULT_LAUNCH_MAX_AGE_SECONDS) -> tuple[int, str, int]:
    if not bot_token or not query or len(query) > 16384 or max_age <= 0:
        raise TelegramLaunchError("telegram_launch_invalid")
    pairs = parse_qsl(query, keep_blank_values=True, max_num_fields=100)
    params = dict(pairs)
    if len(params) != len(pairs):
        raise TelegramLaunchError("telegram_launch_invalid")
    signature = params.pop("hash", "")
    if not signature.isascii() or len(signature) != 64:
        raise TelegramLaunchError("telegram_signature_invalid")
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()

    def valid_hmac(fields: dict[str, str]) -> bool:
        check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    # Telegram's bot-token instructions specify all received fields except
    # 'hash'; this includes the independent Ed25519 'signature' field.
    # Older Mini App implementations calculate the HMAC without that optional
    # field. Both algorithms require a valid HMAC produced using THIS bot's
    # secret; no unsigned identity is ever accepted. The Ed25519 signature
    # is never used as proof of login without Telegram's public-key check.
    complete_match = valid_hmac(params)
    without_ed25519 = dict(params)
    without_ed25519.pop("signature", None)
    legacy_match = (
        "signature" in params and valid_hmac(without_ed25519)
    )
    if not (complete_match or legacy_match):
        raise TelegramLaunchError("telegram_signature_invalid")
    try:
        timestamp = int(params["auth_date"])
        uid = json.loads(params["user"])["id"]
    except (KeyError, ValueError, TypeError) as exc:
        raise TelegramLaunchError("telegram_launch_invalid") from exc
    current = int(time.time()) if now is None else now
    if timestamp > current + DEFAULT_FUTURE_SKEW_SECONDS:
        raise TelegramLaunchError("telegram_clock_skew")
    if current - timestamp >= max_age:
        raise TelegramLaunchError("telegram_launch_expired")
    if type(uid) is not int or not 0 < uid < 2**63:
        raise TelegramLaunchError("telegram_launch_invalid")
    return uid, signature, timestamp + max_age
