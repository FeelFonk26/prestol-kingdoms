"""Persistent Telegram keyboard for a verified shared-world character.

This is chat navigation. Reply-keyboard Web Apps do not carry the signed
user identity that our gameplay requires. The Play text opens a separate
INLINE Web App button issued by the trusted Telegram bot.
"""
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

TG_PLAY = "🎮 Играть"
TG_PROFILE = "👤 Профиль"
TG_CASTLE = "🏰 Замок"
TG_ARMY = "⚔️ Армия"
TG_MARKET = "🏪 Рынок"
TG_DAILY = "🎁 Награда"
TG_VIP = "👑 VIP"
TG_HORNS = "📯 Рога"
TG_RATING = "🏆 Рейтинг"
TG_LINK = "🔗 Привязать ВК"
TG_REQUESTS = "📩 Запросы привязки"
TG_MENU = "🏠 Главное меню"


def ready_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=TG_PLAY)],
            [KeyboardButton(text=TG_PROFILE), KeyboardButton(text=TG_CASTLE)],
            [KeyboardButton(text=TG_ARMY), KeyboardButton(text=TG_MARKET)],
            [KeyboardButton(text=TG_DAILY), KeyboardButton(text=TG_VIP)],
            [KeyboardButton(text=TG_HORNS), KeyboardButton(text=TG_RATING)],
            [KeyboardButton(text=TG_LINK)],
            [KeyboardButton(text=TG_MENU)],
        ],
        resize_keyboard=True, is_persistent=True,
        input_field_placeholder="Выбери действие королевства",
    )
