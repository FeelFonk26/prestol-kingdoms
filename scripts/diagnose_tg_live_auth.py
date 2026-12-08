#!/usr/bin/env python3
"""Read-only diagnose the LIVE Telegram Mini App signature mismatch.

Never print tokens, signed initData, user IDs, API request URLs, or secrets.
Only reads existing service envs and sends a synthetic, read-only status probe
signed with the LOCAL configured bot token. Never creates a player or session.
"""
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from scripts.audit_shared_world import read_environment

API = Path("/etc/prestol-platform-api.env")
BOT = Path("/etc/prestol-platform-bots.env")
EXPECTED = "prestolkingdomsbot"
URL = "http://127.0.0.1:8099/api/auth/status"


def signed_probe(token: str, *, age_seconds: int = 0) -> dict[str, str]:
    data = {
        "auth_date": str(int(time.time()) - age_seconds),
        "user": json.dumps({"id": 9223372036854775806}, separators=(",", ":")),
        "signature": "synthetic-not-a-real-ed25519-signature",
    }
    # Synthetic bot-token HMAC: the independent signature field is included,
    # as in Telegram's bot-token specification. No real player data is used.
    check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"platform": "telegram", "initData": urlencode(data)}


def telegram_username(token: str) -> tuple[bool, str]:
    # No URL, exception, or response header containing token is ever printed.
    url = "https://api.telegram.org/bot" + token + "/getMe"
    try:
        with urlopen(Request(url, method="GET"), timeout=10) as res:
            payload = json.load(res)
        name = payload.get("result", {}).get("username", "")
        if not payload.get("ok") or not isinstance(name, str):
            return False, "Telegram API did not confirm this token"
        return name.casefold() == EXPECTED, name
    except (HTTPError, URLError, OSError, ValueError):
        return False, "Telegram API request failed (token not printed)"


def runtime_status(body: dict[str, str]) -> tuple[int | None, str]:
    request = Request(
        URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            status = response.status
            payload = json.load(response)
        return status, payload.get("error", "ok")
    except HTTPError as err:
        code = err.code
        try:
            payload = json.loads(err.read(1024))
            reason = payload.get("reason") or payload.get("error") or "error"
        except (ValueError, OSError):
            reason = "error"
        return code, str(reason)[:64]
    except (URLError, OSError):
        return None, "API unavailable"


def main() -> int:
    if not API.is_file() or not BOT.is_file():
        print("BLOCKED: deployed API or bot env is missing")
        return 1
    api = read_environment(API)
    bot = read_environment(BOT)
    a = api.get("BOT_TOKEN", "")
    b = bot.get("BOT_TOKEN", "")
    if not a or not b:
        print("BLOCKED: a Telegram token is missing")
        return 1
    print("API/BOT_TOKEN match:", "YES" if hmac.compare_digest(a, b) else "NO")
    good, username = telegram_username(a)
    print("API token getMe username:", username)
    print("Expected @PrestolKingdomsBot:", "YES" if good else "NO")
    all_good = True
    for label, age, expected_status, expected_reason in (
        ("Fresh signed login", 0, 200, "ok"),
        ("20-minute-old signed login", 20 * 60, 200, "ok"),
        ("2-minute-future signed login", -2 * 60, 200, "ok"),
        ("6-minute-future signed login", -6 * 60, 401, "telegram_clock_skew"),
        ("Expired 25-hour-old login", 25 * 60 * 60, 401, "telegram_launch_expired"),
    ):
        status, reason = runtime_status(signed_probe(a, age_seconds=age))
        passed = (status == expected_status and reason == expected_reason)
        print(label + ":", "PASS" if passed else "FAIL",
              "(HTTP " + str(status or "unavailable") + ")")
        all_good &= passed
    print("Signed real-device policy simulation:", "PASS" if all_good else "FAIL")
    print("No account created, no real user data queried by ID, no settings changed.")
    return 0 if all_good and good and hmac.compare_digest(a, b) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Some HTTP/SQL errors embed tokens or connection strings. No tracebacks.
        print("BLOCKED: local diagnostic could not complete")
        raise SystemExit(1)
