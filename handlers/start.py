import asyncio
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery
from aiogram.filters import CommandStart, Command
from database.models import User
from keyboards.inline import main_menu_keyboard, flood_verify_dm_keyboard
from keyboards.reply import main_reply_keyboard
from middlewares.rate_limit import is_user_flood_blocked, unblock_user_flood
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from core.config import settings

router = Router(name="start")

START_TEXT = (
    "👑 **ПРЕСТОЛ | Война королевств** 🏰\n\n"
    "Строй крепость, набирай армию, развивай экономику и сражайся за престол!\n\n"
    "✨ **В твоём королевстве:**\n"
    "• 🎮 **Mini App** — игровая карта и управление крепостью.\n"
    "• 🪙 **Золото** — покупки, найм войск и улучшения.\n"
    "• 💎 **Алмазы** — щиты и дополнительные возможности.\n"
    "• 🏰 **Крепость** — стены, башни и добыча золота.\n"
    "• ⚔️ **Армия** — войска, набеги и защита.\n"
    "• 🏪 **Рынок** — торговля предметами.\n"
    "• 🏆 **Рейтинг** — лучшие королевства.\n\n"
    "👇 *Выбери нужный раздел ниже.*"
)

@router.message(CommandStart())
async def cmd_start(message: Message, current_user: User):
    is_private = (message.chat.type == "private")
    args = message.text.split()[1] if len(message.text.split()) > 1 else ""

    if is_private and settings.ENABLE_PLATFORM_AUTH and args != "verify":
        from handlers.onboarding import send_entry
        await send_entry(message, args)
        return

    # Check if user arrived via flood verification link or is currently flood blocked
    if is_private and (args == "verify" or is_user_flood_blocked(message.from_user.id)):
        await message.answer(
            "🛡️ **ПРОВЕРКА БЕЗОПАСНОСТИ**\n\n"
            "Ты слишком часто отправлял команды в групповом чате.\n\n"
            "Чтобы восстановить доступ, подтверди, что ты не робот, кнопкой ниже:",
            reply_markup=flood_verify_dm_keyboard(),
            parse_mode="Markdown"
        )
        return

    reply_kb = main_reply_keyboard() if is_private else None
    await message.answer(
        START_TEXT,
        reply_markup=reply_kb,
        parse_mode="Markdown"
    )
    await message.answer(
        "🕹️ **Быстрый доступ:**",
        reply_markup=main_menu_keyboard(is_private=is_private)
    )

@router.callback_query(F.data == "do_verify_flood")
async def cb_do_verify_flood(call: CallbackQuery):
    await call.answer("Проверяем аккаунт...")
    try:
        await call.message.edit_text(
            "⏳ **Проверка безопасности...**\n"
            "`[⬛⬛⬛⬛⬛⬛⬛⬛⬛⬛]` 0%\n"
            "Проверяем частоту команд...",
            parse_mode="Markdown"
        )
        await asyncio.sleep(1.5)
        await call.message.edit_text(
            "⏳ **Проверка безопасности...**\n"
            "`[🟩🟩🟩🟩🟩⬛⬛⬛⬛⬛]` 50%\n"
            "Подтверждаем пользователя и снимаем ограничение...",
            parse_mode="Markdown"
        )
        await asyncio.sleep(1.5)
        unblock_user_flood(call.from_user.id)
        is_private = (call.message.chat.type == "private")
        await call.message.edit_text(
            "✅ **ПРОВЕРКА ПРОЙДЕНА!** 🛡️\n\n"
            "Аккаунт успешно подтверждён.\n"
            "Ограничения на команды в группах сняты!\n\n"
            "Можешь вернуться в игровой чат.",
            reply_markup=main_menu_keyboard(is_private=is_private),
            parse_mode="Markdown"
        )
    except Exception as e:
        unblock_user_flood(call.from_user.id)
        await call.message.answer("✅ Проверка завершена! Можешь пользоваться ПРЕСТОЛОМ.")

@router.message(Command("help"))
async def cmd_help(message: Message):
    if settings.ENABLE_PLATFORM_AUTH:
        await message.answer(
            "👑 <b>ПРЕСТОЛ</b>\n\n"
            "Нажми «🎮 Играть» в меню Telegram или отправь /start, чтобы открыть игру.\n"
            "В Mini App доступны крепость, казармы, шахта и защитный щит.\n"
            "Код привязки ВК или Telegram действует 5 минут.",
            parse_mode="HTML",
        )
        return
    help_text = (
        "📜 **Команды ПРЕСТОЛА:**\n\n"
        "🎮 **Основные команды:**\n"
        "• `/profile` or `/me` — профиль героя и казна\n"
        "• `/base` — крепость, стены и шахта\n"
        "• `/army` or `/barracks` — армия и набор войск\n"
        "• `/attack` — атаковать противника (ответить на сообщение или `/attack @username`)\n"
        "• `/shield` — защитить крепость на 12 часов (10 💎)\n"
        "• `/daily` — ежедневное золото и алмазы\n"
        "• `/market` — объявления рынка\n"
        "• `/sell <type> <price> <currency>` — выставить предмет\n"
        "• `/buy <listing_id>` — купить предмет\n"
        "• `/top` or `/leaderboard` — рейтинг\n"
        "• `/vip` — привилегии VIP"
    )
    await message.answer(help_text, parse_mode="Markdown")

@router.callback_query(F.data == "main_menu")
async def cb_main_menu(call: CallbackQuery):
    is_private = (call.message.chat.type == "private")
    try:
        await call.message.edit_text(
            START_TEXT,
            reply_markup=main_menu_keyboard(is_private=is_private),
            parse_mode="Markdown"
        )
    except Exception:
        pass
    await call.answer()
