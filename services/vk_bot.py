"""VK community bot: private messages only, no client-supplied identity."""
import asyncio
import json
import secrets
import aiohttp
from core.config import settings
from core.database import AsyncSessionLocal
from core.logger import logger
from services.platform_accounts import resolve_account, ensure_character


async def vk_call(http, method, **params):
    async with http.post("https://api.vk.com/method/" + method, data={
        **params, "access_token": settings.VK_COMMUNITY_TOKEN, "v": "5.199"
    }) as response:
        response.raise_for_status()
        result = await response.json()
        if "error" in result:
            raise RuntimeError("VK API error " + str(result["error"].get("error_code")))
        return result["response"]


async def handle_message(http, message):
    uid = message.get("from_id")
    if type(uid) is not int or uid <= 0 or message.get("peer_id") != uid or message.get("out"):
        return
    async with AsyncSessionLocal() as db, db.begin():
        account = await resolve_account(db, "vk", uid)
        await ensure_character(db, account, "vk", uid)
    keyboard = {"inline": True, "buttons": [[{"action": {
        "type": "open_link", "label": "👑 Играть",
        "link": f"https://vk.com/app{settings.VK_APP_ID}"
    }}]]}
    await vk_call(http, "messages.send", peer_id=uid,
                  random_id=secrets.randbelow(2147483646)+1,
                  message="Добро пожаловать в ПРЕСТОЛ! Открой игру. Привязка Telegram необязательна.",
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
