"""Chat-first registration in Telegram, never creating accounts on /start.

Only enabled after the Telegram bot is safely switched to the same PostgreSQL
as the VK bot/Mini Apps. Pilot API_ONLY=True does not poll Telegram.
"""
import html
import re
import hashlib
import aiohttp
from uuid import uuid5, NAMESPACE_URL
from sqlalchemy import select
from database.models.platform_identity import PlatformIdentity
from services.vk_bot import (vk_call, _keyboard as vk_keyboard, _text_button as vk_text_button,
                             _menu as vk_menu)
from core.logger import logger

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, BaseFilter
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo,
)
from sqlalchemy.exc import IntegrityError

from core.config import settings
from core.database import AsyncSessionLocal
from services.chat_onboarding import (
    EntryState, entry_state, create_from_chat, issue_link_from_chat,
    stage_link_from_chat, confirm_staged_link_from_chat, cancel_staged_link_from_chat,
    approve_link_from_source, owner_requests, reject_owner_request, profile_from_chat,
    begin_registration, waiting_for_registration_name, propose_registration,
    complete_staged_link_from_chat, pending_link_for_target,
    confirm_registration, cancel_registration,
)
from services.platform_accounts import AccountConflict
from services.gameplay_actions import execute_action
from services.game_rankings import top_characters
from database.crud.market_crud import get_active_listings
from keyboards.platform_reply import (
    ready_reply_keyboard, TG_PLAY, TG_PROFILE, TG_CASTLE, TG_ARMY, TG_MARKET,
    TG_DAILY, TG_RATING, TG_LINK, TG_REQUESTS, TG_MENU, TG_VIP, TG_HORNS,
)

router = Router(name="chat-onboarding")

DEEP_LINK_RE = re.compile(r"^bind_([A-Za-z0-9_-]{43})$")


def keyboard(state: EntryState) -> InlineKeyboardMarkup:
    if state.status == "ready":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎮 Играть",
                                  web_app=WebAppInfo(url=settings.MINI_APP_URL))],
            [InlineKeyboardButton(text="👤 Профиль", callback_data="onb:profile"),
             InlineKeyboardButton(text="🔗 Привязать ВК", callback_data="onb:issue")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚔️ Создать персонажа" if state.status == "new"
                              else "🏰 Продолжить моего персонажа",
                              callback_data="onb:create")],
        [InlineKeyboardButton(text="🔗 У меня уже есть персонаж в ВК",
                              callback_data="onb:existing")],
    ])


def welcome(state: EntryState) -> str:
    if state.status == "ready":
        return (f"👑 <b>С возвращением, {html.escape(state.name or 'воин')}!</b>\n\n"
                "Игровое меню находится в компактной клавиатуре под строкой ввода. "
                "Для входа в Mini App одним нажатием используй синюю кнопку "
                "«🎮 Играть» слева от поля сообщения.")
    if state.status == "legacy":
        return (f"👑 <b>Мы нашли твоего персонажа, {html.escape(state.name or 'воин')}!</b>\n\n"
                "Продолжи игру, чтобы восстановить связь с аккаунтом, сохранив "
                "золото, армию и крепость.")
    if state.status == "incomplete":
        return ("👑 <b>ПРЕСТОЛ | Война королевств</b>\n\n"
                "Мы нашли твою учётную запись без завершённого персонажа. "
                "Нажми «Продолжить», чтобы закончить создание.")
    return ("👑 <b>ПРЕСТОЛ | Война королевств</b>\n\n"
            "Построй крепость, собери армию и завоюй престол.\n"
            "Один персонаж — общий прогресс во ВКонтакте и Telegram.\n\n"
            "<b>Как начнём?</b>")


async def send_entry(message: Message, argument: str = "") -> None:
    if not settings.ENABLE_PLATFORM_AUTH or message.chat.type != "private":
        raise ValueError("Chat onboarding is private-only and requires shared-platform mode")
    who = message.from_user.id
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", argument):
        argument = "bind_" + argument
    if argument.startswith("bind_"):
        match = DEEP_LINK_RE.fullmatch(argument)
        if match is None:
            await message.answer("Ссылка привязки повреждена. Получи новую в ВК.")
            return
        try:
            async with AsyncSessionLocal() as db, db.begin():
                preview = await stage_link_from_chat(
                    db, match.group(1), "telegram", who
                )
        except AccountConflict:
            await message.answer(
                "⚠️ В Telegram уже есть другой персонаж. Мы не будем "
                "автоматически объединять двух героев и рисковать прогрессом."
            )
            return
        except ValueError:
            await message.answer(
                "⚠️ Код недействителен, уже использован или истёк. "
                "Получи новую ссылку в сообщениях ВК."
            )
            return
        await message.answer(
            "🔗 <b>Подтвердить привязку</b>\n\n"
            f"Найден персонаж: <b>{html.escape(preview.name or 'Воин')}</b>.\n"
            "Привязать его к текущему Telegram-аккаунту?",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"onb:confirm:{preview.request_ref}")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data=f"onb:cancel:{preview.request_ref}")],
            ]), parse_mode="HTML"
        )
        return
    async with AsyncSessionLocal.begin() as db:
        state = await entry_state(db, "telegram", who)
        if state.status != "ready":
            pending = await pending_link_for_target(db, "telegram", who)
            if pending is not None:
                if pending.status == "awaiting_owner":
                    # Previously consented target from the two-step version.
                    state = await complete_staged_link_from_chat(
                        db, "telegram", who, pending.request_ref)
                else:
                    state = pending
    if state.status == "awaiting_target":
        await message.answer(
            "🔗 <b>Твой герой найден во ВКонтакте!</b>\n\n"
            f"👑 {html.escape(state.name or 'Воин')}\n"
            "Остался один шаг: подтверди привязку здесь, в Telegram. "
            "После этого сразу появится игровое меню.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Привязать Telegram",
                                      callback_data=f"onb:confirm:{state.request_ref}")],
                [InlineKeyboardButton(text="❌ Отмена",
                                      callback_data=f"onb:cancel:{state.request_ref}")],
            ]), parse_mode="HTML",
        )
        return
    await message.answer(
        welcome(state),
        reply_markup=ready_reply_keyboard() if state.status == "ready" else keyboard(state),
        parse_mode="HTML",
    )


async def _present_ready(call: CallbackQuery, state: EntryState, heading: str) -> None:
    """Consume stale confirmation buttons and display the persistent chat menu."""
    await _reply(call, heading)
    if call.message is not None:
        await call.message.answer(
            welcome(state), reply_markup=ready_reply_keyboard(), parse_mode="HTML"
        )


async def notify_vk_linked(target_id: int, state: EntryState) -> None:
    """Notify the verified VK source when the recipient finishes linking."""
    if not settings.VK_COMMUNITY_TOKEN:
        return
    body, kb = vk_menu(state)
    key = f"vk-link-complete:{target_id}:{state.account_id}".encode()
    random_id = (int.from_bytes(hashlib.blake2s(key, digest_size=4).digest(), "big") & 0x7fffffff) or 1
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as http:
        await vk_call(
            http, "messages.send", peer_id=target_id, random_id=random_id,
            message="✅ Telegram и ВКонтакте связаны!\n\n" + body,
            keyboard=kb,
        )


async def _reply(call: CallbackQuery, text: str, kb=None) -> None:
    if call.message is None:
        return
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except Exception:
        # Old message may be uneditable; reply in the same private chat.
        await call.message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(F.text.regexp(r"^[A-Za-z0-9_-]{43}$"))
async def manual_link_code(message: Message):
    if settings.ENABLE_PLATFORM_AUTH and message.chat.type == "private":
        await send_entry(message, message.text)


@router.message(F.text.in_({
    TG_PLAY, TG_PROFILE, TG_CASTLE, TG_ARMY, TG_MARKET, TG_DAILY, TG_RATING,
    TG_LINK, TG_REQUESTS, TG_MENU, TG_VIP, TG_HORNS, "👑 Играть",
    "🔗 Привязать ВК",
}))
async def shared_menu_message(message: Message):
    """Real buttons under the input field, only in a linked private account."""
    if not settings.ENABLE_PLATFORM_AUTH or message.chat.type != "private":
        return
    uid = message.from_user.id
    text = message.text
    async with AsyncSessionLocal() as db:
        state = await entry_state(db, "telegram", uid)
    if state.status != "ready" or not state.account_id:
        await send_entry(message)
        return
    if text == TG_MENU:
        await message.answer(welcome(state), reply_markup=ready_reply_keyboard(),
                             parse_mode="HTML")
        return
    if text in (TG_PLAY, "👑 Играть"):
        # A ReplyKeyboard Web App uses Telegram's simple-webview mode and does
        # not carry the signed initData needed for a player's private wallet.
        # Send a normal InlineKeyboardButton.web_app; Telegram signs that launch.
        await message.answer(
            "🎮 <b>Открыть игру</b>\n\n"
            "Кнопка ниже запускает игру с подтверждённым входом. Ещё можно нажать «🎮 Играть» рядом с полем ввода.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(
                    text="🎮 Играть",
                    web_app=WebAppInfo(url=settings.MINI_APP_URL),
                )
            ]]), parse_mode="HTML",
        )
        return
    if text in (TG_LINK, "🔗 Привязать ВК"):
        async with AsyncSessionLocal() as db:
            profile = await profile_from_chat(db, "telegram", uid)
        if profile.vk_connected:
            await message.answer("✅ Telegram и ВКонтакте уже связаны. Прогресс общий.",
                                 reply_markup=ready_reply_keyboard())
            return
        try:
            async with AsyncSessionLocal() as db, db.begin():
                token, _ = await issue_link_from_chat(db, "telegram", uid)
        except ValueError:
            await message.answer("⚠️ Привязка сейчас недоступна. Открой главное меню.")
            return
        url = f"https://vk.me/club{settings.VK_GROUP_ID}?ref=bind_{token}"
        await message.answer(
            "🔗 <b>Привязать ВКонтакте</b>\n\n"
            "Открой сообщения сообщества и подтверди героя один раз. "
            "Привязка завершится сразу.\n"
            f"Если ссылка не передала код, пришли его вручную: <code>{html.escape(token)}</code>\n"
            "Код действует 5 минут.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="📲 Перейти во ВКонтакте", url=url)
            ]]), parse_mode="HTML",
        )
        return
    if text == TG_REQUESTS:
        async with AsyncSessionLocal() as db:
            requests = await owner_requests(db, "telegram", uid)
        if not requests:
            await message.answer("📩 Активных запросов привязки нет.",
                                 reply_markup=ready_reply_keyboard())
            return
        buttons = [[
            InlineKeyboardButton(text=f"✅ Разрешить №{i}", callback_data=f"onb:allow:{target}:{ref}"),
            InlineKeyboardButton(text=f"❌ Отклонить №{i}", callback_data=f"onb:deny:{target}:{ref}")
        ] for i, (target, ref) in enumerate(requests[:10], start=1)]
        await message.answer("📩 <b>Запросы привязки</b>\n\nОдобряй только свой аккаунт.",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
                             parse_mode="HTML")
        return
    if text == TG_DAILY:
        request_id = str(uuid5(NAMESPACE_URL, f"prestol:telegram:message:{uid}:{message.message_id}"))
        try:
            async with AsyncSessionLocal() as db, db.begin():
                result = await execute_action(db, state.account_id,
                    {"action": "claim_daily", "request_id": request_id})
        except ValueError:
            await message.answer("⚠️ Не удалось получить награду. Проверь доступность задания.")
            return
        await message.answer(
            f"{result['message']}\n\n🪙 {result['gold']:,} золота  |  💎 {result['diamonds']:,} алмазов",
            reply_markup=ready_reply_keyboard(),
        )
        return
    if text == TG_VIP:
        await message.answer(
            "👑 <b>Королевский VIP</b>\n\n"
            "Удвоенная ежедневная награда и +50% к добыче шахты.\n"
            "Покупка за игровые алмазы. Выбери срок:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ 2 дня · 100 💎", callback_data="onb:vip:2d")],
                [InlineKeyboardButton(text="✅ 7 дней · 300 💎", callback_data="onb:vip:7d")],
                [InlineKeyboardButton(text="✅ 28 дней · 1000 💎", callback_data="onb:vip:28d")],
            ]),
        )
        return
    if text == TG_HORNS:
        await message.answer(
            "📯 <b>Рога для набегов</b>\n\n"
            "Восстановить один боевой рог за 3 игровых алмаза? "
            "Если запас полный, алмазы не спишутся.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Восстановить 1 рог · 3 💎",
                                     callback_data="onb:horn")
            ]]),
        )
        return
    if text == TG_RATING:
        async with AsyncSessionLocal() as db:
            players = await top_characters(db, "gold", limit=10)
        ranking = ("\n".join(
            f"{entry['rank']}. {html.escape(entry['name'])} — {entry['score']:,} 🪙"
            for entry in players
        ) if players else "Рейтинг пока пуст.")
        await message.answer("🏆 <b>Богатейшие королевства</b>\n\n" + ranking,
                             reply_markup=ready_reply_keyboard(), parse_mode="HTML")
        return
    if text == TG_MARKET:
        async with AsyncSessionLocal() as db:
            offers = await get_active_listings(db, limit=5)
        lines = ("\n".join(
            f"#{offer.id} {html.escape(offer.item_name)} — {offer.price:,} "
            f"{'💎' if offer.currency == 'DIAMOND' else '🪙'}"
            for offer in offers
        ) if offers else "Пока нет предложений.")
        await message.answer("🏪 <b>Общий рынок TG и VK</b>\n\n" + lines +
                             "\n\nДля покупки и продажи открой «🎮 Играть».",
                             reply_markup=ready_reply_keyboard(), parse_mode="HTML")
        return
    async with AsyncSessionLocal() as db:
        profile = await profile_from_chat(db, "telegram", uid)
    if text == TG_PROFILE:
        content = (f"👤 <b>{html.escape(profile.name)}</b>\n\n"
                   f"🪙 {profile.gold:,}  |  💎 {profile.diamonds:,}\n"
                   f"🏰 Крепость: уровень {profile.castle_level}\n"
                   f"⚔️ Войск: {profile.troops:,}\n"
                   f"🔗 Telegram: {'✅' if profile.telegram_connected else '❌'}"
                   f"  ВК: {'✅' if profile.vk_connected else '❌'}")
    elif text == TG_CASTLE:
        content = (f"🏰 <b>Замок {html.escape(profile.name)}</b>\n\n"
                   f"Уровень крепости: {profile.castle_level}\n"
                   f"Казна: {profile.gold:,} 🪙\n"
                   "Улучшения доступны через «🎮 Играть».")
    else:
        content = (f"⚔️ <b>Армия {html.escape(profile.name)}</b>\n\n"
                   f"Всего войск: {profile.troops:,}\n"
                   "Найм и сражения доступны через «🎮 Играть».")
    await message.answer(content, reply_markup=ready_reply_keyboard(), parse_mode="HTML")


class HasUnconfirmedRegistration(BaseFilter):
    async def __call__(self, message: Message) -> bool:
        if (not settings.ENABLE_PLATFORM_AUTH or message.chat.type != "private"
                or not message.from_user or not message.text or message.text.startswith("/")):
            return False
        async with AsyncSessionLocal() as db:
            return await waiting_for_registration_name(db, "telegram", message.from_user.id)


@router.message(HasUnconfirmedRegistration())
async def receive_registration_name(message: Message):
    try:
        async with AsyncSessionLocal() as db, db.begin():
            draft = await propose_registration(db, "telegram", message.from_user.id, message.text)
    except (ValueError, IntegrityError):
        await message.answer("Имя должно содержать 2–24 символа: буквы, цифры, пробел или дефис. Попробуй другое.")
        return
    await message.answer(
        "👑 <b>Твой будущий герой</b>\n\n"
        f"Имя: <b>{html.escape(draft.name)}</b>\n\n"
        "Это новый персонаж. Если уже играешь в ВК, выбери привязку вместо создания.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Создать героя", callback_data=f"onb:reg_confirm:{draft.request_ref}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"onb:reg_cancel:{draft.request_ref}")]
        ])
    )


async def notify_vk_owner(owner_id: int, target_id: int, name: str, request_ref: str) -> None:
    """After target consent is committed, notify the verified VK account owner."""
    if not settings.VK_COMMUNITY_TOKEN:
        return
    safe_name = " ".join((name or "Игрок Telegram").split())[:64]
    key = f"vk-link:{owner_id}:{target_id}:{request_ref}".encode()
    random_id = (int.from_bytes(hashlib.blake2s(key, digest_size=4).digest(), "big") & 0x7fffffff) or 1
    keyboard = vk_keyboard([
        vk_text_button("✅ Подтвердить связь", payload={"link_action": "allow", "target": target_id, "ref": request_ref}),
        vk_text_button("❌ Отклонить", color="negative", payload={"link_action": "deny", "target": target_id, "ref": request_ref}),
    ])
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
        await vk_call(http, "messages.send", peer_id=owner_id, random_id=random_id,
                      message=f"🔗 Запрос на привязку\nTelegram: {safe_name}\n\nРазрешай только если это твой аккаунт.",
                      keyboard=keyboard)


@router.callback_query(F.data.startswith("onb:"))
async def onboarding_callback(call: CallbackQuery):
    if not settings.ENABLE_PLATFORM_AUTH or not call.message or call.message.chat.type != "private":
        await call.answer("Недоступно", show_alert=True)
        return
    await call.answer()
    uid = call.from_user.id
    action = (call.data or "").removeprefix("onb:")
    try:
        if action.startswith("vip:") or action == "horn":
            # Browsing the main menu is free. Only this verified explicit
            # callback may purchase; stable ID prevents retry double-charges.
            plan = action.split(":", 1)[1] if action.startswith("vip:") else None
            if plan is not None and plan not in ("2d", "7d", "28d"):
                raise ValueError("Invalid VIP plan")
            async with AsyncSessionLocal() as db, db.begin():
                ready = await entry_state(db, "telegram", uid)
                if ready.status != "ready" or not ready.account_id:
                    raise ValueError("Character required")
                operation = "buy_vip" if plan is not None else "recharge_horn"
                key = str(uuid5(NAMESPACE_URL,
                    f"prestol:telegram:confirm:{uid}:{call.message.message_id}:{action}"))
                args = {"plan_key": plan} if plan is not None else {}
                result = await execute_action(db, ready.account_id,
                    {"action": operation, "request_id": key, **args})
            await _reply(call,
                f"{html.escape(result['message'])}\n\n"
                f"🪙 Золото: {result['gold']:,} | 💎 Алмазы: {result['diamonds']:,}")
        elif action == "create":
            async with AsyncSessionLocal() as db, db.begin():
                before = await entry_state(db, "telegram", uid)
                if before.status in ("new", "incomplete"):
                    ref = await begin_registration(db, "telegram", uid)
                    state = None
                else:
                    state = await create_from_chat(db, "telegram", uid)
                    ref = None
            if ref:
                await _reply(call, "⚔️ <b>Как зовут твоего героя?</b>\n\n"
                             "Отправь имя сообщением (2–24 символа).\n"
                             "Уже есть герой во ВКонтакте? Не создавай второго, выбери привязку.",
                             InlineKeyboardMarkup(inline_keyboard=[
                                 [InlineKeyboardButton(text="❌ Отмена", callback_data=f"onb:reg_cancel:{ref}")]
                             ]))
            else:
                await _present_ready(call, state, "✅ <b>Твой персонаж готов!</b>")
        elif action.startswith("reg_confirm:"):
            async with AsyncSessionLocal() as db, db.begin():
                state = await confirm_registration(db, "telegram", uid, action.split(":")[1])
            await _present_ready(call, state,
                f"✅ <b>Добро пожаловать, {html.escape(state.name)}!</b> "
                "Крепость и стартовые ресурсы готовы.")
        elif action.startswith("reg_cancel:"):
            async with AsyncSessionLocal() as db, db.begin():
                await cancel_registration(db, "telegram", uid, action.split(":")[1])
                state = await entry_state(db, "telegram", uid)
            await _reply(call, welcome(state), keyboard(state))
        elif action == "profile":
            async with AsyncSessionLocal() as db:
                profile = await profile_from_chat(db, "telegram", uid)
            connected_tg = "✅" if profile.telegram_connected else "❌"
            connected_vk = "✅" if profile.vk_connected else "❌"
            await _reply(call,
                f"👤 <b>Профиль: {html.escape(profile.name)}</b>\n\n"
                f"🪙 Золото: {profile.gold:,}\n💎 Алмазы: {profile.diamonds:,}\n"
                f"🏰 Крепость: уровень {profile.castle_level}\n⚔️ Войска: {profile.troops:,}\n\n"
                f"🔗 Telegram {connected_tg} | ВКонтакте {connected_vk}",
                None)
        elif action == "issue":
            async with AsyncSessionLocal() as db, db.begin():
                token, target = await issue_link_from_chat(db, "telegram", uid)
            if target != "vk":
                raise ValueError("Wrong linking direction")
            vk_url = (
                f"https://vk.me/club{settings.VK_GROUP_ID}?ref=bind_{token}"
                if settings.VK_GROUP_ID > 0 else None
            )
            buttons = []
            if vk_url:
                buttons.append([InlineKeyboardButton(
                    text="📲 Открыть сообщения ВКонтакте", url=vk_url
                )])
            # Navigation is in the persistent keyboard; only cross-platform
            # links and explicit confirmations belong in the message.
            await _reply(
                call, "🔗 <b>Привязка ВКонтакте</b>\n\n"
                "Если кнопка откроет чат и ВК предложит «Начать», нажми её. "
                "Подтверди найденного героя. Если запрос не подставился, "
                "пришли код ниже в личные сообщения сообщества.\n\n"
                f"<code>{html.escape(token)}</code>\n\n"
                "Код действует 5 минут. Не передавай его другим.",
                InlineKeyboardMarkup(inline_keyboard=buttons)
            )
        elif action == "existing":
            await _reply(
                call, "🔗 <b>У тебя уже есть герой во ВКонтакте?</b>\n\n"
                "Открой сообщения сообщества ВК, где ты играешь, "
                "нажми «Привязать Telegram» и перейди по одноразовой ссылке. "
                "Вернувшись сюда, подтверди найденного персонажа.\n\n"
                "Не нажимай «Создать», чтобы не получить второго героя.",
                InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="↩️ В меню", callback_data="onb:menu")]
                ])
            )
        elif action.startswith("confirm:"):
            # Confirming the verified TG recipient is the FINAL link action.
            # The VK source already authorised a short-lived one-use token.
            async with AsyncSessionLocal() as db, db.begin():
                state = await complete_staged_link_from_chat(
                    db, "telegram", uid, action.split(":")[1])
                owner = (await db.execute(select(PlatformIdentity).where(
                    PlatformIdentity.account_id == state.account_id,
                    PlatformIdentity.platform == "vk"))).scalar_one()
                owner_id = owner.external_id
            await _present_ready(call, state,
                "✅ <b>Telegram и ВКонтакте связаны!</b> Один герой, общий прогресс.")
            try:
                await notify_vk_linked(owner_id, state)
            except Exception as exc:
                logger.warning("VK link-complete notification failed: %s", type(exc).__name__)
        elif action.startswith("cancel:"):
            async with AsyncSessionLocal() as db, db.begin():
                await cancel_staged_link_from_chat(db, "telegram", uid, action.split(":")[1])
            await _reply(call, "Привязка отменена. Твой персонаж не изменён.",
                         InlineKeyboardMarkup(inline_keyboard=[
                             [InlineKeyboardButton(text="↩️ В меню", callback_data="onb:menu")]
                         ]))
        elif action == "requests":
            async with AsyncSessionLocal() as db:
                requests = await owner_requests(db, "telegram", uid)
            buttons = [[InlineKeyboardButton(text=f"✅ Разрешить №{index}", callback_data=f"onb:allow:{target}:{ref}"), InlineKeyboardButton(text=f"❌ Отклонить №{index}", callback_data=f"onb:deny:{target}:{ref}")] for index, (target, ref) in enumerate(requests[:10], start=1)]
            buttons.append([InlineKeyboardButton(text="Назад", callback_data="onb:menu")])
            await _reply(call, "🔗 <b>Подтверждение привязки ВКонтакте</b>\n\nРазрешай только свой запрос." if requests else "Нет активных запросов.", InlineKeyboardMarkup(inline_keyboard=buttons))
        elif action.startswith("deny:"):
            _, target, ref = action.split(":")
            async with AsyncSessionLocal() as db, db.begin():
                await reject_owner_request(db, "telegram", uid, int(target), ref)
            await _reply(call, "Привязка отклонена.", InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="В меню", callback_data="onb:menu")]]))
        elif action.startswith("allow:"):
            _, target, ref = action.split(":")
            async with AsyncSessionLocal() as db, db.begin():
                state = await approve_link_from_source(db, "telegram", uid, int(target), ref)
            await _present_ready(
                call, state, "✅ <b>Аккаунты Telegram и ВКонтакте связаны!</b>"
            )
            try:
                await notify_vk_linked(int(target), state)
            except Exception as exc:
                logger.warning("VK final link notification failed: %s", type(exc).__name__)
        elif action == "menu":
            async with AsyncSessionLocal() as db:
                state = await entry_state(db, "telegram", uid)
            if state.status == "ready":
                await _present_ready(call, state, "🏠 <b>Главное меню</b>")
            else:
                await _reply(call, welcome(state), keyboard(state))
    except AccountConflict:
        await _reply(call, "⚠️ На обеих платформах уже есть разные персонажи. "
                     "Автоматически объединять их опасно; ни один не изменён.")
    except (ValueError, IntegrityError):
        await _reply(call, "⚠️ Действие не выполнено. Код мог устареть или "
                     "аккаунт уже привязан. Открой /start и попробуй снова.")

