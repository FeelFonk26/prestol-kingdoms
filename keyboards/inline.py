from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from core.config import settings

def main_menu_keyboard(is_private: bool = True) -> InlineKeyboardMarkup:
    if is_private:
        launch_btn = InlineKeyboardButton(text="🎮 Играть в ПРЕСТОЛ", web_app=WebAppInfo(url=settings.MINI_APP_URL))
    else:
        # In Group Chats, using t.me/<bot>/<app> launches the Mini App directly inside Telegram
        launch_btn = InlineKeyboardButton(
            text="🎮 Играть в ПРЕСТОЛ",
            url=f"https://t.me/{settings.BOT_USERNAME}/{settings.MINI_APP_SHORT_NAME}"
        )
        
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [launch_btn],
            [
                InlineKeyboardButton(text="👤 Профиль", callback_data="view_profile"),
                InlineKeyboardButton(text="🏰 Замок", callback_data="view_base")
            ],
            [
                InlineKeyboardButton(text="⚔️ Армия", callback_data="view_army"),
                InlineKeyboardButton(text="🏪 Рынок", callback_data="view_market")
            ],
            [
                InlineKeyboardButton(text="🎁 Награда", callback_data="claim_daily"),
                InlineKeyboardButton(text="🏆 Рейтинг", callback_data="view_leaderboard")
            ],
            [
                InlineKeyboardButton(text="👑 VIP", callback_data="view_vip")
            ]
        ]
    )

def base_actions_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⛏️ Собрать золото", callback_data="base_collect"),
                InlineKeyboardButton(text="🛠️ Починить стену", callback_data="base_repair")
            ],
            [
                InlineKeyboardButton(text="🏰 Улучшить крепость", callback_data="base_up_hq"),
                InlineKeyboardButton(text="⛏️ Улучшить шахту", callback_data="base_up_mine")
            ],
            [
                InlineKeyboardButton(text="🧱 Улучшить стену", callback_data="base_up_wall"),
                InlineKeyboardButton(text="🗼 Улучшить башни", callback_data="base_up_turret")
            ],
            [
                InlineKeyboardButton(text="🛡️ Включить щит (10 💎)", callback_data="base_shield")
            ],
            [
                InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")
            ]
        ]
    )

def army_actions_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚔️ Нанять 10 пехотинцев (200 🪙)", callback_data="train_infantry_10"),
                InlineKeyboardButton(text="🏹 Нанять 10 лучников (500 🪙)", callback_data="train_archer_10")
            ],
            [
                InlineKeyboardButton(text="🛡️ Нанять 2 осадных (500 🪙)", callback_data="train_siege_2"),
                InlineKeyboardButton(text="⛺ Улучшить казармы", callback_data="army_up_barracks")
            ],
            [
                InlineKeyboardButton(text="⚔️ Найти цель набега", callback_data="find_target"),
                InlineKeyboardButton(text="📯 Восстановить рог (3 💎)", callback_data="recharge_horn")
            ],
            [
                InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")
            ]
        ]
    )

def battle_report_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚔️ Новый набег", callback_data="find_target"),
                InlineKeyboardButton(text="📯 Восстановить рог (3 💎)", callback_data="recharge_horn")
            ],
            [
                InlineKeyboardButton(text="🏰 Моя крепость", callback_data="view_base"),
                InlineKeyboardButton(text="⛺ Казармы", callback_data="view_army")
            ]
        ]
    )

def flood_warning_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"🔐 Проверка в личке (@{settings.BOT_USERNAME})", url=f"https://t.me/{settings.BOT_USERNAME}?start=verify")
            ]
        ]
    )

def flood_verify_dm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Я не робот (3 сек.)", callback_data="do_verify_flood")
            ]
        ]
    )

def market_actions_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить объявления", callback_data="market_refresh"),
                InlineKeyboardButton(text="➕ Как продавать", callback_data="market_sell_guide")
            ],
            [
                InlineKeyboardButton(text="👑 Стать VIP (торговля 💎)", callback_data="view_vip"),
                InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")
            ]
        ]
    )

def leaderboard_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💰 Богатейшие", callback_data="lb_richest"),
                InlineKeyboardButton(text="🏰 Сильнейшие крепости", callback_data="lb_bases")
            ],
            [
                InlineKeyboardButton(text="⚔️ Сильнейшие армии", callback_data="lb_armies"),
                InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")
            ]
        ]
    )

def vip_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💎 VIP на 2 дня (100 💎)", callback_data="buy_vip_2d"),
                InlineKeyboardButton(text="⭐ VIP на 7 дней (300 💎)", callback_data="buy_vip_7d")
            ],
            [
                InlineKeyboardButton(text="👑 VIP на 28 дней (1 000 💎)", callback_data="buy_vip_28d")
            ],
            [
                InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")
            ]
        ]
    )
