"""Fetch a player's Telegram portrait server-side without revealing the bot token.

Only an authenticated, linked Telegram identity may call this service; see
services.auth_api.player_avatar. A photo is optional and is never gameplay data.
"""
import re
from aiohttp import ClientSession, ClientTimeout, ClientError

MAX_AVATAR_BYTES = 750_000
FILE_PATH = re.compile(r"^[a-zA-Z0-9_./-]{1,240}$")


async def fetch_telegram_avatar(telegram_id: int, bot_token: str) -> bytes | None:
    """Return a small JPEG/PNG/WebP portrait or None for no/unavailable photo.

    Bot API and file requests stay entirely on the server. Do not return the
    getFile URL, which embeds the bot credential.
    """
    if not isinstance(telegram_id, int) or telegram_id <= 0 or not bot_token:
        return None
    base = f"https://api.telegram.org/bot{bot_token}/"
    try:
        async with ClientSession(timeout=ClientTimeout(total=7), trust_env=False) as client:
            async with client.get(base + "getUserProfilePhotos",
                                  params={"user_id": telegram_id, "limit": 1}) as response:
                if response.status != 200:
                    return None
                data = await response.json()
            if not data.get("ok"):
                return None
            pictures = data.get("result", {}).get("photos") or []
            if not pictures or not pictures[0]:
                return None
            # Telegram returns progressively larger sizes. Prefer the smallest
            # image >= 160px; avoid downloading an unnecessarily large portrait.
            candidates = sorted(pictures[0], key=lambda photo: photo.get("width", 0))
            photo = next((item for item in candidates if item.get("width", 0) >= 160), candidates[-1])
            file_id = photo.get("file_id")
            if not isinstance(file_id, str):
                return None
            async with client.get(base + "getFile", params={"file_id": file_id}) as response:
                if response.status != 200:
                    return None
                file_info = await response.json()
            path = file_info.get("result", {}).get("file_path", "")
            if not file_info.get("ok") or not FILE_PATH.fullmatch(path) or ".." in path:
                return None
            url = f"https://api.telegram.org/file/bot{bot_token}/{path}"
            async with client.get(url) as response:
                if response.status != 200:
                    return None
                if response.content_length and response.content_length > MAX_AVATAR_BYTES:
                    return None
                chunks = bytearray()
                async for chunk in response.content.iter_chunked(64_000):
                    chunks.extend(chunk)
                    if len(chunks) > MAX_AVATAR_BYTES:
                        return None
                return bytes(chunks) if chunks else None
    except (ClientError, TimeoutError, ValueError, TypeError, KeyError):
        return None
