from datetime import datetime
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from database.models import User

router = Router(name="profile")

def format_profile_card(user: User) -> str:
    if user.is_vip and user.membership_expires_at:
        diff = user.membership_expires_at - datetime.utcnow()
        days_left = max(0, diff.days)
        hours_left = int(diff.seconds // 3600)
        vip_status = f"👑 VIP: осталось {days_left} дн. {hours_left} ч."
    elif user.is_vip:
        vip_status = "👑 VIP активен"
    else:
        vip_status = "🌱 Обычный игрок"

    base_hq = user.base.hq_level if user.base else 1
    wall_status = f"{user.base.wall_hp}/{user.base.max_wall_hp}" if user.base else "Нет данных"
    defense_pwr = user.base.defense_power if user.base else 0
    shield_status = "🛡️ Активен" if (user.base and user.base.is_shielded) else "❌ Неактивен"

    army_troops = user.army.total_troops if user.army else 0
    army_power = user.army.total_attack_power if user.army else 0

    from services.battle_engine import get_current_raid_horns
    horns, rem_secs = get_current_raid_horns(user)
    horn_txt = f"{horns}/3" if horns >= 3 else f"{horns}/3 (следующий через {rem_secs//60} мин.)"

    return (
        f"👤 **ПРОФИЛЬ ПРАВИТЕЛЯ** 🏛️\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🏷️ **Имя:** {user.full_name}\n"
        f"🆔 **ID персонажа:** {user.telegram_id}\n"
        f"🎖️ **Статус:** {vip_status}\n\n"
        f"💰 **Казна:**\n"
        f"• 🪙 **Золото:** {user.gold_coins:,}\n"
        f"• 💎 **Алмазы:** {user.diamonds:,}\n\n"
        f"🏰 **Крепость и защита:**\n"
        f"• Уровень цитадели: {base_hq}\n"
        f"• Прочность стены: {wall_status}\n"
        f"• Сила обороны: {defense_pwr} 🛡️\n"
        f"• Защитный щит: {shield_status}\n\n"
        f"⚔️ **Армия:**\n"
        f"• Войск: {army_troops}\n"
        f"• Сила атаки: {army_power} 💥\n"
        f"• 📯 Боевые рога: {horn_txt}\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"💡 *Улучшай крепость и набирай войска, чтобы усилить королевство.*"
    )

def profile_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🏰 Замок", callback_data="view_base"),
                InlineKeyboardButton(text="⚔️ Армия", callback_data="view_army")
            ],
            [
                InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")
            ]
        ]
    )

@router.message(Command("profile"))
@router.message(Command("me"))
@router.message(Command("balance"))
@router.message(F.text == "👤 Profile")
async def show_profile_message(message: Message, current_user: User):
    await message.answer(
        format_profile_card(current_user),
        reply_markup=profile_keyboard(),
        parse_mode="Markdown"
    )

from aiogram.exceptions import TelegramBadRequest

@router.callback_query(F.data == "view_profile")
async def show_profile_callback(call: CallbackQuery, current_user: User):
    try:
        await call.message.edit_text(
            format_profile_card(current_user),
            reply_markup=profile_keyboard(),
            parse_mode="Markdown"
        )
    except TelegramBadRequest as e:
        if "message is not modified" in str(e):
            pass
        else:
            raise
    await call.answer()
