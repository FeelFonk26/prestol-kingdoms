"""Compact collapsible Telegram keyboard for a verified shared-world character.

This is chat navigation. Telegram's blue system 'Play' menu button opens the signed Mini App
in one tap. The visible reply-keyboard 'Play' needs an additional signed
launch button; a direct reply-keyboard Web App has empty initData.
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
            [KeyboardButton(text=TG_PLAY)],
            [KeyboardButton(text=TG_PROFILE), KeyboardButton(text=TG_CASTLE),
             KeyboardButton(text=TG_ARMY)],
            [KeyboardButton(text=TG_MARKET), KeyboardButton(text=TG_DAILY),
             KeyboardButton(text=TG_VIP)],
            [KeyboardButton(text=TG_HORNS), KeyboardButton(text=TG_RATING),
             KeyboardButton(text=TG_LINK)],
            [KeyboardButton(text=TG_MENU)],
        ],
        # Let Android/Telegram collapse the custom keyboard after a tap
        # while keeping it available through the keyboard toggle icon.
        # The bot cannot override the operating system's Back key.
        resize_keyboard=True, one_time_keyboard=True, is_persistent=False,
        input_field_placeholder="Выбери действие королевства",
    )
