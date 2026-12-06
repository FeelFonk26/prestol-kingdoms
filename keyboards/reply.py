from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

def main_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="🏰 Замок"),
                KeyboardButton(text="👤 Профиль"),
                KeyboardButton(text="⚔️ Армия")
            ],
            [
                KeyboardButton(text="🏪 Market"),
                KeyboardButton(text="🎁 Награда"),
                KeyboardButton(text="🏆 Рейтинг")
            ]
        ],
        resize_keyboard=True,
        input_field_placeholder="Select an option or type /help..."
    )
