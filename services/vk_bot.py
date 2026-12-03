"""VK community bot: private messages only, no client-supplied identity."""
import asyncio
import json
import secrets
import hashlib
import aiohttp
from core.config import settings
from core.logger import logger


async def vk_call(http, method, **params):
    async with http.post("https://api.vk.com/method/" + method, data={
        **params, "access_token": settings.VK_COMMUNITY_TOKEN, "v": "5.199"
    }) as response:
        response.raise_for_status()
        result = await response.json()
        if "error" in result:
            raise RuntimeError("VK API error " + str(result["error"].get("error_code")))
        return result["response"]


def reply_random_id(uid, message):
    # Stable idempotency key protects against replayed Long Poll events.
    identifier = message.get("id") or message.get("conversation_message_id")
    if type(identifier) is int and identifier > 0:
        digest = hashlib.blake2s(f"{uid}:{identifier}".encode(), digest_size=4).digest()
        return (int.from_bytes(digest, "big") & 0x7fffffff) or 1
    return secrets.randbelow(2147483646) + 1


async def handle_message(http, message):
    uid = message.get("from_id")
    if type(uid) is not int or uid <= 0 or message.get("peer_id") != uid or message.get("out"):
        return
    # Respond to explicit entry commands only; VK delivers every private message here.
    # Otherwise normal player messages would trigger repeated welcome spam.
    text = message.get("text", "")
    if not isinstance(text, str) or text.strip().casefold() not in (
        "/start", "start", "начать", "играть", "меню", "помощь", "/help"
    ):
        return
    keyboard = {"inline": True, "buttons": [[{"action": {
        "type": "open_link", "label": "👑 Играть",
        "link": f"https://vk.com/app{settings.VK_APP_ID}"
    }}]]}
    await vk_call(http, "messages.send", peer_id=uid,
                  random_id=reply_random_id(uid, message),
                  message="Добро пожаловать в ПРЕСТОЛ! Открой игру. При входе можно создать персонажа или привязать существующий аккаунт Telegram.",
                  keyboard=json.dumps(keyboard, ensure_ascii=False))


async def run_vk_bot():
    if not settings.VK_COMMUNITY_TOKEN or not settings.VK_GROUP_ID:
        return
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as http:
        while True:
            try:
                server = await vk_call(http, "groups.getLongPollServer", group_id=settings.VK_GROUP_ID)
                ts = server["ts"]
                while True:
                    async with http.get(server["server"], params={
                        "act": "a_check", "key": server["key"], "ts": ts, "wait": 25
                    }) as response:
                        response.raise_for_status()
                        data = await response.json()
                    if data.get("failed"):
                        if data["failed"] == 1 and "ts" in data:
                            ts = data["ts"]
                            continue
                        break
                    ts = data["ts"]
                    for update in data.get("updates", []):
                        if update.get("type") == "message_new":
                            try:
                                await handle_message(http, update["object"]["message"])
                            except Exception as exc:
                                logger.warning("VK message processing failed: %s", type(exc).__name__)
            except Exception as exc:
                logger.warning("VK polling failed: %s", type(exc).__name__)
                await asyncio.sleep(5)
