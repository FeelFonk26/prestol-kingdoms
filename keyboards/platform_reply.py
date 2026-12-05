"""Persistent Telegram keyboard for a verified shared-world character.

This is chat navigation. Telegram's blue system 'Play' menu button
opens the signed Mini App in one tap. A reply-keyboard Web App has empty
initData, so it must NOT replace the authenticated system button.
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
TG_LINK = "🔗 Привязка"
TG_REQUESTS = "📩 Запросы привязки"
TG_MENU = "🏠 Главное меню"


def ready_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=TG_PROFILE), KeyboardButton(text=TG_CASTLE),
             KeyboardButton(text=TG_ARMY)],
            [KeyboardButton(text=TG_MARKET), KeyboardButton(text=TG_DAILY),
             KeyboardButton(text=TG_VIP)],
            [KeyboardButton(text=TG_HORNS), KeyboardButton(text=TG_RATING),
             KeyboardButton(text=TG_LINK)],
        ],
        resize_keyboard=True, is_persistent=True,
        input_field_placeholder="Выбери действие королевства",
    )
