"""Persistent Telegram keyboard for a verified shared-world character.

This is chat navigation. The only Web App button uses the configured HTTPS
origin; other actions are handled by trusted private-chat messages.
"""
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, WebAppInfo
from core.config import settings

TG_PLAY = "👑 Играть"
TG_PROFILE = "👤 Профиль"
TG_CASTLE = "🏰 Замок"
TG_ARMY = "⚔️ Армия"
TG_MARKET = "🏪 Рынок"
TG_DAILY = "🎁 Награда"
TG_RATING = "🏆 Рейтинг"
TG_LINK = "🔗 Привязать ВК"
TG_REQUESTS = "📩 Запросы привязки"
TG_MENU = "🏠 Главное меню"


def ready_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=TG_PLAY, web_app=WebAppInfo(url=settings.MINI_APP_URL))],
            [KeyboardButton(text=TG_PROFILE), KeyboardButton(text=TG_CASTLE)],
            [KeyboardButton(text=TG_ARMY), KeyboardButton(text=TG_MARKET)],
            [KeyboardButton(text=TG_DAILY), KeyboardButton(text=TG_RATING)],
            [KeyboardButton(text=TG_LINK), KeyboardButton(text=TG_REQUESTS)],
            [KeyboardButton(text=TG_MENU)],
        ],
        resize_keyboard=True, is_persistent=True,
        input_field_placeholder="Выбери действие королевства",
    )
