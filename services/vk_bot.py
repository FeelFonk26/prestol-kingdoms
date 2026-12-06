"""VK community bot: private messages only, no client-supplied identity."""
import asyncio
import json
import secrets
import hashlib
import aiohttp
import re
from uuid import uuid5, NAMESPACE_URL
from services.gameplay_actions import execute_action
from services.game_rankings import top_characters
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from database.models.platform_identity import PlatformIdentity, PlayerAccount
from database.crud.market_crud import get_active_listings, ALLOWED_ITEM_TYPES
from services.inventory import inventory_summary
from core.database import AsyncSessionLocal
from services.chat_onboarding import (
    EntryState, entry_state, create_from_chat, issue_link_from_chat,
    stage_link_from_chat, confirm_staged_link_from_chat, cancel_staged_link_from_chat,
    approve_link_from_source, owner_requests, reject_owner_request, profile_from_chat,
    begin_registration, waiting_for_registration_name, propose_registration,
    pending_link_for_target, complete_staged_link_from_chat,
    confirm_registration, cancel_registration,
)
from services.platform_accounts import AccountConflict
from core.config import settings
from core.logger import logger


class VKAPIError(RuntimeError):
    """Safe VK error: numeric code and method only, never API response or token."""
    def __init__(self, method: str, code: int):
        self.method = method
        self.code = code if type(code) is int else -1
        super().__init__(f"VK API {method} failed with code {self.code}")


async def vk_call(http, method, **params):
    async with http.post("https://api.vk.com/method/" + method, data={
        **params, "access_token": settings.VK_COMMUNITY_TOKEN, "v": "5.199"
    }) as response:
        response.raise_for_status()
        result = await response.json()
        if "error" in result:
            raise VKAPIError(method, result["error"].get("error_code"))
        return result["response"]


def reply_random_id(uid, message):
    # Stable idempotency key protects against replayed Long Poll events.
    identifier = message.get("id") or message.get("conversation_message_id")
    if type(identifier) is int and identifier > 0:
        digest = hashlib.blake2s(f"{uid}:{identifier}".encode(), digest_size=4).digest()
        return (int.from_bytes(digest, "big") & 0x7fffffff) or 1
    return secrets.randbelow(2147483646) + 1



# Keyboard labels are fixed bot-authored commands; the sender identity always
# comes from a trusted private VK Long Poll update, never from payload/text IDs.
VK_CREATE = "⚔️ Создать персонажа"
VK_CONTINUE = "🏰 Продолжить моего персонажа"
VK_EXISTING = "🔗 У меня уже есть персонаж"
VK_LINK_TG = "🔗 Привязка"
VK_PROFILE = "👤 Профиль"
VK_CASTLE = "🏰 Замок"
VK_ARMY = "⚔️ Армия"
VK_DAILY = "🎁 Награда"
VK_VIP = "👑 VIP"
VK_RECHARGE = "📯 Рога"
VK_TOP = "🏆 Рейтинг"
VK_MARKET = "🏪 Рынок"
VK_TOP_GOLD = "🪙 Богатейшие"
VK_TOP_ARMY = "⚔️ Сильнейшие"
VK_TOP_CASTLE = "🏰 Крепости"
VK_CONFIRM = "✅ Подтвердить привязку"
VK_CANCEL = "❌ Отмена"
VK_MENU = "🏠 Главное меню"
VK_CHECK_LINK = "🔄 Проверить привязку"
VK_CODE = re.compile(r"^[A-Za-z0-9_-]{43}$")
VK_REF = re.compile(r"^bind_([A-Za-z0-9_-]{43})$")


def _text_button(label, *, color="primary", payload=None):
    action = {"type": "text", "label": label}
    if payload is not None:
        action["payload"] = json.dumps(payload)
    return {"action": action, "color": color}


def _url_button(label, url, *, color=None):
    # VK's open_link action does not support button.color. Sending color
    # can reject the WHOLE keyboard in messages.send (error 911).
    # Keep a direct Mini App link instead of faking a green text button.
    return {"action": {"type": "open_link", "label": label, "link": url}}


def _keyboard(*rows, inline=True):
    return json.dumps(
        {"inline": inline, "one_time": False,
         "buttons": [button if isinstance(button, list) else [button] for button in rows]},
        ensure_ascii=False
    )


def _menu(state):
    if state.status == "awaiting_owner":
        return (
            "⏳ <b>Привязка ещё НЕ завершена</b>\n\n"
            f"👑 Найден герой: {state.name or 'Воин'}\n\n"
            "✅ Ты подтвердил запрос во ВКонтакте.\n"
            "🔐 Теперь владелец героя должен подтвердить его в Telegram.\n\n"
            "Открой личные сообщения @PrestolKingdomsBot, нажми "
            "После подтверждения привязка сразу завершится.\n\n"
            "Не создавай второго персонажа. Код действует 5 минут.",
            _keyboard(
                _url_button("📲 Открыть Telegram", "https://t.me/PrestolKingdomsBot"),
                _text_button(VK_CHECK_LINK),
                inline=True,
            ),
        )
    if state.status == "awaiting_target":
        return (
            "🔗 <b>Привязка начата, но не подтверждена</b>\n\n"
            f"👑 Найден герой: {state.name or 'Воин'}\n"
            "Подтверди запрос здесь, чтобы сразу открыть своего героя.\n"
            "Нового персонажа создавать не нужно.",
            _keyboard(
                _text_button(VK_CONFIRM, payload={
                    "link_action": "confirm", "ref": state.request_ref,
                }),
                _text_button(VK_CHECK_LINK),
                inline=True,
            ),
        )
    if state.status == "ready":
        return (
            f"👑 С возвращением, {state.name or 'воин'}!\n"
            "Твоё королевство готово. Главное меню теперь всегда под полем сообщения.",
            _keyboard(
                _url_button("🎮 Играть", f"https://vk.com/app{settings.VK_APP_ID}",
                            color="positive"),
                [_text_button(VK_PROFILE), _text_button(VK_CASTLE),
                 _text_button(VK_ARMY)],
                [_text_button(VK_MARKET), _text_button(VK_DAILY),
                 _text_button(VK_VIP)],
                [_text_button(VK_RECHARGE), _text_button(VK_TOP),
                 _text_button(VK_LINK_TG)],
                _text_button(VK_MENU, color="secondary"),
                inline=False,
            )
        )
    if state.status == "legacy":
        return (
            f"👑 Мы нашли твоего персонажа, {state.name or 'воин'}!\n"
            "Продолжи, чтобы вернуть доступ без потери ресурсов.",
            _keyboard(_text_button(VK_CONTINUE), _text_button(VK_EXISTING))
        )
    if state.status == "incomplete":
        return (
            "👑 Учётная запись есть, но персонаж ещё не создан.\n"
            "Продолжи только если хочешь создать нового героя.",
            _keyboard(_text_button(VK_CONTINUE), _text_button(VK_EXISTING))
        )
    return (
        "👑 ПРЕСТОЛ | Война королевств\n\n"
        "Построй крепость, собери армию и завоюй престол.\n"
        "Один персонаж — общий прогресс ВК и Telegram.\n\n"
        "Как начнём?",
        _keyboard(_text_button(VK_CREATE), _text_button(VK_EXISTING))
    )


def verified_vk_action_id(uid: int, message: dict) -> str:
    """Deterministic receipt key derived from trusted VK update metadata.

    Never accept a request_id from client-supplied payload, which would permit
    arbitrary replays or accidental duplicate VIP purchases.
    """
    message_id = message.get("id") or message.get("conversation_message_id")
    if type(message_id) is not int or message_id <= 0 or type(uid) is not int or uid <= 0:
        raise ValueError("Cannot verify VK message identity for an economic action")
    return str(uuid5(NAMESPACE_URL, f"prestol:vk:message:{uid}:{message_id}"))


async def _send_vk(http, uid, message, text, keyboard):
    try:
        await vk_call(
            http, "messages.send", peer_id=uid,
            random_id=reply_random_id(uid, message), message=text, keyboard=keyboard
        )
    except VKAPIError as exc:
        # Keep diagnostics actionable and safe for journal sharing: never
        # include VK error object, request params, message contents, tokens,
        # user IDs or URL-embedded secrets.
        logger.warning("VK messages.send failed: code=%d", exc.code)
        if exc.code != 911:
            raise
        # Fail soft if VK rejects a newly rolled-out keyboard format. A
        # minimal ordinary keyboard is known-safe and lets the player reopen
        # the menu without losing access or creating a second character.
        fallback = _keyboard(_text_button(VK_MENU), inline=False)
        await vk_call(
            http, "messages.send", peer_id=uid,
            random_id=reply_random_id(uid, message),
            message="⚠️ Основное меню обновляется. Нажми «Главное меню».",
            keyboard=fallback,
        )


async def notify_telegram_owner(http, source_id: int, target_id: int,
                                target_name: str, request_ref: str) -> None:
    """Send an actionable message only to the owner verified in PostgreSQL."""
    if not settings.BOT_TOKEN:
        return
    name = " ".join((target_name or "Игрок ВКонтакте").split())[:64]
    payload = {
        "chat_id": source_id,
        "text": f"🔗 Запрос на привязку\nВКонтакте: {name}\n\nРазрешай только если это твой аккаунт.",
        "reply_markup": {"inline_keyboard": [[
            {"text": "✅ Подтвердить связь", "callback_data": f"onb:allow:{target_id}:{request_ref}"},
            {"text": "❌ Отклонить", "callback_data": f"onb:deny:{target_id}:{request_ref}"},
        ]]},
    }
    async with http.post(f"https://api.telegram.org/bot{settings.BOT_TOKEN}/sendMessage", json=payload) as reply:
        reply.raise_for_status()
        response = await reply.json()
        if not response.get("ok"):
            raise RuntimeError("Telegram source notification rejected")


async def notify_telegram_linked(http, target_id: int, name: str) -> None:
    """Tell the verified target that source approval completed; show chat menu."""
    from keyboards.platform_reply import ready_reply_keyboard
    markup = ready_reply_keyboard().model_dump(mode="json", exclude_none=True)
    payload = {
        "chat_id": target_id,
        "text": "✅ Аккаунты Telegram и ВКонтакте связаны!\n\n"
                f"👑 {name or 'Воин'}, твой персонаж общий для обеих платформ.\n"
                "Главное меню появилось внизу чата.",
        "reply_markup": markup,
    }
    async with http.post(
        f"https://api.telegram.org/bot{settings.BOT_TOKEN}/sendMessage", json=payload
    ) as response:
        response.raise_for_status()
        body = await response.json()
        if not body.get("ok"):
            raise RuntimeError("Telegram linked-account notification rejected")


async def handle_platform_message(http, message, uid, content):
    """All account operations are transactional on a SINGLE shared PostgreSQL.

    Never use this mode with the original live SQLite game still active.
    """
    words = content.strip()
    game_payload = None
    try:
        payload = json.loads(message.get("payload") or "{}")
        if isinstance(payload, dict) and payload.get("game_action") in (
                "buy_vip", "recharge_horn", "market_buy", "market_cancel", "market_sell"):
            # VK sender comes ONLY from the trusted private message event;
            # button payload is untrusted economic input and is validated in
            # execute_action under the linked account and receipt lock.
            game_payload = payload
        if isinstance(payload, dict) and payload.get("link_action") in ("confirm", "cancel"):
            label = VK_CONFIRM if payload["link_action"] == "confirm" else VK_CANCEL
            words = f"{label} {payload.get('ref')}"
        if isinstance(payload, dict) and payload.get("link_action") in ("allow", "deny"):
            verb = "Разрешить" if payload["link_action"] == "allow" else "Отклонить"
            words = f"{verb} {payload.get('target')} {payload.get('ref')}"
        if isinstance(payload, dict) and payload.get("registration_action") in ("confirm", "cancel"):
            words = f"reg_{payload['registration_action']} {payload.get('ref')}"
    except (ValueError, TypeError):
        pass
    normal = words.casefold()
    start = {"/start", "start", "начать", "играть", "меню", "помощь", "/help", VK_MENU.casefold(), "↩️ в меню", VK_CHECK_LINK.casefold()}
    try:
        # A vk.me/club<ID>?ref=bind_TOKEN link passes 'ref' in the trusted
        # message_new event when the player presses Start in the VK chat.
        # We still require a separate confirmation; ref does not authenticate
        # or create an account. Manual code entry remains a fallback.
        referral = message.get("ref")
        referral_match = VK_REF.fullmatch(referral) if isinstance(referral, str) else None
        if normal in start and referral_match:
            async with AsyncSessionLocal() as db, db.begin():
                preview = await stage_link_from_chat(
                    db, referral_match.group(1), "vk", uid
                )
            body = (
                "🏰 Персонаж найден!\n\n"
                f"👑 {preview.name or 'Воин'}\n\n"
                "Привязать этого героя из Telegram к текущему ВКонтакте?"
            )
            keyboard = _keyboard(_text_button(VK_CONFIRM, payload={"link_action":"confirm","ref":preview.request_ref}),
                                 _text_button(VK_CANCEL, color="negative", payload={"link_action":"cancel","ref":preview.request_ref}))
        elif normal in start:
            async with AsyncSessionLocal() as db, db.begin():
                state = await entry_state(db, "vk", uid)
                if state.status != "ready":
                    pending = await pending_link_for_target(db, "vk", uid)
                    if pending is not None:
                        if pending.status == "awaiting_owner":
                            # Recover pending confirmations made before the
                            # one-step release; the VK user already consented.
                            state = await complete_staged_link_from_chat(
                                db, "vk", uid, pending.request_ref)
                        else:
                            state = pending
            body, keyboard = _menu(state)
        elif words == VK_CREATE:
            async with AsyncSessionLocal() as db, db.begin():
                ref = await begin_registration(db, "vk", uid)
            body = ("⚔️ Как назовём твоего героя?\n\n"
                    "Отправь имя одним сообщением (2–24 символа).\n"
                    "Уже есть персонаж в Telegram? Не создавай второго — привяжи его.")
            keyboard = _keyboard(_text_button(VK_CANCEL, color="negative",
                payload={"registration_action":"cancel", "ref":ref}))
        elif words == VK_CONTINUE:
            async with AsyncSessionLocal() as db, db.begin():
                before = await entry_state(db, "vk", uid)
                if before.status == "legacy":
                    state = await create_from_chat(db, "vk", uid)
                    ref = None
                else:
                    ref = await begin_registration(db, "vk", uid)
                    state = None
            if state:
                body, keyboard = _menu(state)
                body = "✅ Персонаж восстановлен!\n\n" + body
            else:
                body = "⚔️ Напиши имя твоего героя, чтобы завершить создание."
                keyboard = _keyboard(_text_button(VK_CANCEL, color="negative",
                    payload={"registration_action":"cancel", "ref":ref}))
        elif re.fullmatch(r"reg_confirm [a-f0-9]{24}", words):
            async with AsyncSessionLocal() as db, db.begin():
                state = await confirm_registration(db, "vk", uid, words.split()[-1])
            body, keyboard = _menu(state)
            body = "✅ Герой создан!\n\n" + body
        elif re.fullmatch(r"reg_cancel [a-f0-9]{24}", words):
            async with AsyncSessionLocal() as db, db.begin():
                await cancel_registration(db, "vk", uid, words.split()[-1])
                state = await entry_state(db, "vk", uid)
            body, keyboard = _menu(state)
        elif words == VK_EXISTING:
            body = (
                "🔗 Уже играешь в Telegram?\n\n"
                "Открой @PrestolKingdomsBot в Telegram, выбери "
                "«Привязать ВКонтакте» и получи одноразовый код.\n"
                "Вернись в этот чат и отправь код одним сообщением.\n"
                "Если герой создан во ВК, нажми «В меню» и выбери «Привязать Telegram»."
            )
            keyboard = _keyboard(
                _url_button("📲 Открыть Telegram", "https://t.me/PrestolKingdomsBot"),
                _text_button(VK_MENU, color="secondary"),
            )
        elif words in (VK_PROFILE, VK_CASTLE, VK_ARMY):
            async with AsyncSessionLocal() as db:
                profile = await profile_from_chat(db, "vk", uid)
            if words == VK_PROFILE:
                tg = "✅" if profile.telegram_connected else "❌"
                vk = "✅" if profile.vk_connected else "❌"
                body = (f"👤 Профиль: {profile.name}\n\n"
                        f"🪙 Золото: {profile.gold:,}\n💎 Алмазы: {profile.diamonds:,}\n"
                        f"🏰 Крепость: уровень {profile.castle_level}\n⚔️ Войска: {profile.troops:,}\n\n"
                        f"🔗 Telegram {tg} | ВКонтакте {vk}")
            elif words == VK_CASTLE:
                body = (f"🏰 Замок {profile.name}\n\n"
                        f"Крепость: уровень {profile.castle_level}\n"
                        f"Казна: {profile.gold:,} 🪙\n"
                        "Улучшения доступны после входа в Mini App.")
            else:
                body = (f"⚔️ Армия {profile.name}\n\n"
                        f"Всего войск: {profile.troops:,}\n"
                        "Найм и сражения доступны после входа в Mini App.")
            # Ordinary information screens never replace the player's
            # persistent main keyboard with duplicate inline navigation.
            keyboard = _menu(EntryState("ready", profile.name))[1]
        elif words == VK_MARKET:
            async with AsyncSessionLocal() as db:
                ready = await entry_state(db, "vk", uid)
                if ready.status != "ready" or not ready.account_id:
                    raise ValueError("Сначала создай или восстанови персонажа")
                account = await db.get(PlayerAccount, ready.account_id)
                if account is None or account.legacy_telegram_id is None:
                    raise ValueError("Персонаж не найден")
                own = account.legacy_telegram_id
                stock = await inventory_summary(db, own)
                listings = await get_active_listings(db, limit=6)
            stock_lines = [
                f"• {ALLOWED_ITEM_TYPES.get(item['type'], item['type'])}: "
                f"{item['available']} свободно, {item['reserved']} на рынке"
                for item in stock
            ]
            listing_lines = [
                f"#{item.id} {item.item_name}: {item.price:,} "
                f"{'💎' if item.currency == 'DIAMOND' else '🪙'}"
                for item in listings
            ]
            body = (
                "🏪 Рынок королевств — общий для ТГ и ВК.\n\n"
                "Мои предметы:\n" + ("\n".join(stock_lines) if stock_lines else "Пока нет") +
                "\n\nОбъявления:\n" + ("\n".join(listing_lines) if listing_lines else "Пока нет") +
                "\n\nВыставить: /sell SHIELD 100 GOLD\n"
                "Купить: /buy 123\nСнять своё: /cancel_sell 123\n"
                "Или открой Mini App для удобной торговли."
            )
            buttons = []
            for listing in listings:
                mine = listing.seller_id == own
                buttons.append(_text_button(
                    ("↩️ Снять" if mine else "🛒 Купить") + f" #{listing.id} · {listing.price:,}",
                    payload={"game_action": "market_cancel" if mine else "market_buy",
                             "listing_id": listing.id}
                ))
            keyboard = _keyboard(*buttons) if buttons else _menu(ready)[1]
        elif (words in (VK_DAILY, "🎁 Ежедневная награда") or game_payload or
              normal.split(" ", 1)[0] in ("/sell", "/buy", "/cancel_sell")):
            request_id = verified_vk_action_id(uid, message)
            if game_payload:
                action = game_payload["game_action"]
                keys = {
                    "buy_vip": ("plan_key",),
                    "recharge_horn": (),
                    "market_sell": ("item_type", "price", "currency"),
                    "market_buy": ("listing_id",),
                    "market_cancel": ("listing_id",),
                }[action]
                args = {key: game_payload.get(key) for key in keys}
            elif words in (VK_DAILY, "🎁 Ежедневная награда"):
                action, args = "claim_daily", {}
            else:
                command = words.split()
                if command[0].casefold() == "/sell" and len(command) == 4:
                    action = "market_sell"
                    args = {"item_type": command[1].upper(),
                            "price": int(command[2]),
                            "currency": command[3].upper()}
                elif command[0].casefold() in ("/buy", "/cancel_sell") and len(command) == 2:
                    action = "market_buy" if command[0].casefold() == "/buy" else "market_cancel"
                    args = {"listing_id": int(command[1])}
                else:
                    raise ValueError("Некорректная команда рынка")
            async with AsyncSessionLocal() as db, db.begin():
                ready = await entry_state(db, "vk", uid)
                if ready.status != "ready" or not ready.account_id:
                    raise ValueError("Создай или восстанови персонажа перед действием")
                payload_action = {"action": action, "request_id": request_id, **args}
                result = await execute_action(db, ready.account_id, payload_action)
            body, keyboard = _menu(ready)
            body = (result["message"] + "\n\n"
                    + f"🪙 Золото: {result['gold']:,} | 💎 Алмазы: {result['diamonds']:,}"
                    + "\n\n" + body)
        elif words == VK_VIP:
            body = ("👑 Королевский VIP\n\n"
                    "Удвоенная ежедневная награда и +50% к добыче шахты.\n"
                    "Покупка только за игровые алмазы. Выбери план:")
            keyboard = _keyboard(
                _text_button("✅ 2 дня · 100 💎", payload={"game_action":"buy_vip","plan_key":"2d"}),
                _text_button("✅ 7 дней · 300 💎", payload={"game_action":"buy_vip","plan_key":"7d"}),
                _text_button("✅ 28 дней · 1000 💎", payload={"game_action":"buy_vip","plan_key":"28d"}),
            )
        elif words == VK_TOP:
            body = "🏆 Рейтинг королевств\n\nВыбери, что сравниваем:"
            # Keep only choice buttons where another selection is needed.
            keyboard = _keyboard(
                [_text_button(VK_TOP_GOLD), _text_button(VK_TOP_ARMY)],
                _text_button(VK_TOP_CASTLE),
            )
        elif words in (VK_TOP_GOLD, VK_TOP_ARMY, VK_TOP_CASTLE):
            mode = {VK_TOP_GOLD: "gold", VK_TOP_ARMY: "army", VK_TOP_CASTLE: "castle"}[words]
            async with AsyncSessionLocal() as db:
                state = await entry_state(db, "vk", uid)
                if state.status != "ready":
                    raise ValueError("Сначала создай или восстанови персонажа")
                ratings = await top_characters(db, mode, limit=10)
            heading = {"gold": "🪙 Богатейшие", "army": "⚔️ Сильнейшие",
                       "castle": "🏰 Крепости"}[mode]
            body = heading + "\n\n" + ("\n".join(
                f"{item['rank']}. {item['name']} — {item['score']:,}"
                for item in ratings) if ratings else "В рейтинге пока никого нет")
            # Keep only choice buttons where another selection is needed.
            keyboard = _keyboard(
                [_text_button(VK_TOP_GOLD), _text_button(VK_TOP_ARMY)],
                _text_button(VK_TOP_CASTLE),
            )
        elif words in (VK_RECHARGE, "📯 Восстановить рог"):
            body = ("📯 Восстановить один боевой рог за 3 игровых алмаза?\n"
                    "При максимальном запасе покупка не спишет алмазы.")
            keyboard = _keyboard(
                _text_button("✅ Восстановить 1 рог · 3 💎",
                             payload={"game_action":"recharge_horn"}),
            )
        elif words in (VK_LINK_TG, "🔗 Привязать Telegram"):
            async with AsyncSessionLocal() as db, db.begin():
                profile = await profile_from_chat(db, "vk", uid)
                if profile.telegram_connected:
                    token = None
                else:
                    token, target = await issue_link_from_chat(db, "vk", uid)
                    if target != "telegram":
                        raise ValueError("Unexpected target")
            if token is None:
                body = "✅ Telegram и ВКонтакте уже связаны. Прогресс общий."
                keyboard = _menu(EntryState("ready", profile.name))[1]
            else:
                url = f"https://t.me/{settings.BOT_USERNAME}?start=bind_{token}"
                body = (
                    "🔗 Привязка Telegram\n\n"
                    "Нажми кнопку ниже и подтверди вход в Telegram-боте.\n"
                    "Тот же персонаж и весь прогресс останутся общими.\n"
                    "Ссылка одноразовая и действует 5 минут. Не передавай её другим.\n\n"
                    f"Если ссылка не открывается, отправь код в Telegram: {token}"
                )
                keyboard = _keyboard(
                    _url_button("📲 Подключить Telegram", url),
                )
        elif VK_CODE.fullmatch(words):
            async with AsyncSessionLocal() as db, db.begin():
                preview = await stage_link_from_chat(db, words, "vk", uid)
            body = (
                "🏰 Персонаж найден!\n\n"
                f"👑 {preview.name or 'Воин'}\n\n"
                "Привязать этого героя из Telegram к текущему ВКонтакте?"
            )
            keyboard = _keyboard(
                _text_button(VK_CONFIRM, payload={"link_action":"confirm","ref":preview.request_ref}),
                _text_button(VK_CANCEL, color="negative", payload={"link_action":"cancel","ref":preview.request_ref}),
            )
        elif words.startswith(VK_CONFIRM + " "):
            # The verified VK user's confirmation FINISHES linking.
            # A separate approval in the originating TG bot is unnecessary.
            async with AsyncSessionLocal() as db, db.begin():
                state = await complete_staged_link_from_chat(
                    db, "vk", uid, words.split()[-1])
            body, keyboard = _menu(state)
            body = "✅ Telegram и ВКонтакте связаны! Один герой, общий прогресс.\n\n" + body
        elif words == "Запросы привязки":
            async with AsyncSessionLocal() as db:
                requests = await owner_requests(db, "vk", uid)
            body = "🔗 Подтверждение привязки Telegram\n\nРазрешай только свой запрос." if requests else "Нет активных запросов."
            keyboard = _keyboard(*[[_text_button(f"✅ Разрешить №{i}", payload={"link_action":"allow","target":target,"ref":ref}), _text_button(f"❌ Отклонить №{i}", color="negative", payload={"link_action":"deny","target":target,"ref":ref})] for i, (target, ref) in enumerate(requests[:4], start=1)], _text_button(VK_MENU))
        elif re.fullmatch(r"Отклонить [0-9]{1,19} [a-f0-9]{24}", words):
            async with AsyncSessionLocal() as db, db.begin():
                await reject_owner_request(db, "vk", uid, int(words.split()[1]), words.split()[2])
            body = "Привязка отклонена."
            keyboard = _keyboard(_text_button(VK_MENU))
        elif re.fullmatch(r"Разрешить [0-9]{1,19} [a-f0-9]{24}", words):
            target_id = int(words.split()[1])
            async with AsyncSessionLocal() as db, db.begin():
                state = await approve_link_from_source(db, "vk", uid, target_id, words.split()[2])
            try:
                await notify_telegram_linked(http, target_id, state.name)
            except Exception as exc:
                logger.warning("Telegram final link notification failed: %s", type(exc).__name__)
            body, keyboard = _menu(state)
            body = "✅ Аккаунты связаны! Telegram и ВКонтакте теперь используют одного героя.\n\n" + body
        elif words.startswith(VK_CANCEL + " "):
            async with AsyncSessionLocal() as db, db.begin():
                await cancel_staged_link_from_chat(db, "vk", uid, words.split()[-1])
            body = "Привязка отменена. Прогресс не изменён."
            keyboard = _keyboard(_text_button(VK_MENU))
        else:
            async with AsyncSessionLocal() as db:
                pending_name = await waiting_for_registration_name(db, "vk", uid)
            if not pending_name:
                return
            try:
                async with AsyncSessionLocal() as db, db.begin():
                    draft = await propose_registration(db, "vk", uid, words)
            except ValueError:
                body = "Имя: от 2 до 24 символов, используй буквы, цифры, пробел или дефис."
                keyboard = _keyboard(_text_button(VK_MENU, color="secondary"))
            else:
                body = (f"👑 Создать героя «{draft.name}»?\n\n"
                        "Если уже играешь в Telegram, выбери привязку вместо создания.")
                keyboard = _keyboard(
                    _text_button("✅ Создать героя", payload={
                        "registration_action":"confirm", "ref":draft.request_ref
                    }),
                    _text_button(VK_CANCEL, color="negative", payload={
                        "registration_action":"cancel", "ref":draft.request_ref
                    }),
                )
    except AccountConflict:
        body = ("⚠️ На разных платформах уже существуют два персонажа. "
                "Автоматическое объединение может уничтожить прогресс, "
                "поэтому ничего не изменено.")
        keyboard = _keyboard(_text_button(VK_MENU))
    except (ValueError, IntegrityError):
        body = ("⚠️ Действие не выполнено. Код мог истечь или аккаунт уже связан. "
                "Начни заново через меню.")
        keyboard = _keyboard(_text_button(VK_MENU))
    await _send_vk(http, uid, message, body, keyboard)


async def handle_message(http, message):
    uid = message.get("from_id")
    if type(uid) is not int or uid <= 0 or message.get("peer_id") != uid or message.get("out"):
        return
    # VK delivers all private messages; only explicit onboarding actions
    # should cause a reply. Never register a user on the initial "Начать".
    text = message.get("text", "")
    if not isinstance(text, str):
        return
    if settings.ENABLE_PLATFORM_AUTH:
        return await handle_platform_message(http, message, uid, text)
    if text.strip().casefold() not in (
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
                                if isinstance(exc, VKAPIError):
                                    logger.warning("VK message processing failed: method=%s code=%d",
                                                   exc.method, exc.code)
                                else:
                                    logger.warning("VK message processing failed: %s",
                                                   type(exc).__name__)
            except Exception as exc:
                logger.warning("VK polling failed: %s", type(exc).__name__)
                await asyncio.sleep(5)
