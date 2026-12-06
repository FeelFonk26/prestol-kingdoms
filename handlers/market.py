from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User
from database.crud.user_crud import buy_vip
from database.crud.market_crud import (
    get_active_listings,
    create_market_listing,
    buy_market_item,
    cancel_market_listing,
    ALLOWED_ITEM_TYPES
)
from keyboards.inline import market_actions_keyboard, vip_keyboard

router = Router(name="market")

async def format_market_overview(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    listings = await get_active_listings(session, limit=10)
    
    if not listings:
        text = (
            "🏪 **РЫНОК ПРЕСТОЛА** 🪙💎\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "📦 *На рынке пока нет объявлений.*\n\n"
            "Размести первое объявление командой:\n"
            "`/sell <item_type> <price> <currency>`\n\n"
            "💡 Доступные предметы:\n"
            + "\n".join([f"• `{k}`: {v}" for k, v in ALLOWED_ITEM_TYPES.items()])
        )
        return text, market_actions_keyboard()

    lines = [
        "🏪 **РЫНОК ПРЕСТОЛА** 🪙💎",
        "━━━━━━━━━━━━━━━━━━━━━",
        "🛒 *Активные объявления:*\n"
    ]

    inline_buttons = []
    for item in listings:
        curr_emoji = "💎" if item.currency == "DIAMOND" else "🪙"
        seller_name = item.seller.full_name if item.seller else "Торговец"
        lines.append(
            f"🏷️ **Объявление №{item.id}:** {item.item_name}\n"
            f"   💰 Цена: `{item.price:,} {curr_emoji}` | 👤 Продавец: `{seller_name}`\n"
            f"   👉 Команда покупки: `/buy {item.id}`\n"
        )
        inline_buttons.append([
            InlineKeyboardButton(
                text=f"🛒 Купить №{item.id} ({item.price:,} {curr_emoji})",
                callback_data=f"buy_item_{item.id}"
            )
        ])

    lines.append("━━━━━━━━━━━━━━━━━━━━━")
    lines.append("💡 *Выставить предмет:* `/sell <type> <price> <GOLD|DIAMOND>`")
    lines.append("👑 *Для продажи за алмазы требуется VIP.*")

    # Add navigation buttons
    inline_buttons.append([
        InlineKeyboardButton(text="🔄 Обновить", callback_data="market_refresh"),
        InlineKeyboardButton(text="👑 VIP", callback_data="view_vip")
    ])
    inline_buttons.append([
        InlineKeyboardButton(text="🔙 Главное меню", callback_data="main_menu")
    ])

    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=inline_buttons)

@router.message(Command("market"))
@router.message(F.text == "🏪 Market")
async def cmd_market(message: Message, session: AsyncSession):
    text, kb = await format_market_overview(session)
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@router.callback_query(F.data == "view_market")
@router.callback_query(F.data == "market_refresh")
async def cb_market(call: CallbackQuery, session: AsyncSession):
    text, kb = await format_market_overview(session)
    try:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")
    except Exception:
        pass
    await call.answer("Рынок обновлён!")

@router.callback_query(F.data == "market_sell_guide")
async def cb_sell_guide(call: CallbackQuery):
    guide = (
        "📖 **КАК ПРОДАВАТЬ НА РЫНКЕ** 🏪\n\n"
        "Для выставления предмета используй команду:\n"
        "`/sell <item_type> <price> <currency>`\n\n"
        "📌 **Доступные предметы:**\n"
        "• `SHIELD` - Защитный щит на 12 часов\n"
        "• `TROOP_CRATE` - 100 пехотинцев и 50 лучников\n"
        "• `WALL_REPAIR` - +500 прочности стены\n"
        "• `RESOURCE_PACK` - +25 000 золота\n\n"
        "💎 **Валюта:**\n"
        "• `GOLD` - Доступно всем игрокам.\n"
        "• `DIAMOND` - Только для **👑 VIP-игроков**!\n\n"
        "👉 *Пример:* `/sell TROOP_CRATE 4500 GOLD`"
    )
    back_kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Вернуться на рынок", callback_data="view_market")]])
    await call.message.edit_text(guide, reply_markup=back_kb, parse_mode="Markdown")
    await call.answer()

@router.message(Command("sell"))
async def cmd_sell(message: Message, current_user: User, session: AsyncSession):
    # Syntax: /sell <item_type> <price> <currency>
    args = message.text.split() if message.text else []
    if len(args) < 4:
        await message.answer(
            "⚠️ **Формат:** `/sell <type> <price> <GOLD|DIAMOND>`\n"
            "• Пример: `/sell SHIELD 15000 GOLD`\n"
            "• Типы: `SHIELD`, `TROOP_CRATE`, `WALL_REPAIR`, `RESOURCE_PACK`",
            parse_mode="Markdown"
        )
        return

    item_type = args[1]
    try:
        price = int(args[2])
    except ValueError:
        await message.answer("❌ Цена должна быть числом!")
        return

    currency = args[3]
    success, msg = await create_market_listing(session, current_user, item_type, currency, price)
    await message.answer(msg, parse_mode="Markdown")

@router.message(Command("cancel_sell"))
async def cmd_cancel_sell(message: Message, current_user: User, session: AsyncSession):
    args = message.text.split() if message.text else []
    if len(args) != 2 or not args[1].isdigit() or int(args[1]) <= 0:
        await message.answer("Формат: /cancel_sell <номер объявления>")
        return
    success, msg = await cancel_market_listing(session, current_user, int(args[1]))
    await message.answer(msg)


@router.message(Command("buy"))
async def cmd_buy(message: Message, current_user: User, session: AsyncSession):
    args = message.text.split() if message.text else []
    if len(args) < 2:
        await message.answer("⚠️ **Формат:** `/buy <listing_id>` (например, `/buy 1`)")
        return

    try:
        listing_id = int(args[1])
    except ValueError:
        await message.answer("❌ Номер объявления должен быть числом!")
        return

    success, msg = await buy_market_item(session, current_user, listing_id)
    await message.answer(msg, parse_mode="Markdown")

@router.callback_query(F.data.startswith("buy_item_"))
async def cb_buy_item(call: CallbackQuery, current_user: User, session: AsyncSession):
    item_id_str = call.data.split("_")[-1]
    if item_id_str.isdigit():
        success, msg = await buy_market_item(session, current_user, int(item_id_str))
        await call.answer(msg, show_alert=True)
        # Update overview
        text, kb = await format_market_overview(session)
        await call.message.edit_text(text, reply_markup=kb, parse_mode="Markdown")

# VIP Handlers
@router.message(Command("vip"))
@router.callback_query(F.data == "view_vip")
async def show_vip_menu(event: Message | CallbackQuery, current_user: User):
    from datetime import datetime
    now = datetime.utcnow()
    if current_user.is_vip and current_user.membership_expires_at and current_user.membership_expires_at > now:
        diff = current_user.membership_expires_at - now
        days = diff.days
        hours = diff.seconds // 3600
        status = f"✨👑 **VIP АКТИВЕН** ({days} дн. {hours} ч. осталось) 👑✨"
    else:
        status = "🌱 **ОБЫЧНЫЙ ИГРОК** (бесплатно)"

    text = (
        f"👑 **КОРОЛЕВСКИЙ VIP** 💎\n"
        f"━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎖️ Статус: {status}\n"
        f"💎 Твой баланс: `{current_user.diamonds:,}` алмазов\n\n"
        f"🌟 **Преимущества VIP:**\n"
        f"• ✨👑 **Золотое имя:** выделение в рейтингах и профиле.\n"
        f"• 💎 **Diamond Market Trading**: List & sell kingdom assets for pure алмазов!\n"
        f"• 🎁 **Двойные награды:** больше золота и алмазов за `/daily` !\n"
        f"• ⛏️ **Ускоренная шахта:** +50% к добыче золота.\n"
        f"• 🛡️ **Оповещения:** уведомления об окончании защиты крепости.\n"
        f"• 🔮 **В будущем:** особые войска, льготы и титулы.\n\n"
        f"💎 **Выбери срок VIP:**\n"
        f"• 💎 `100 💎` ➔ **VIP на 2 дня**\n"
        f"• ⭐ `300 💎` ➔ **VIP на 7 дней**\n"
        f"• 👑 `1,000 💎` ➔ **VIP на 28 дней**\n"
        f"*(Новый срок добавляется к оставшемуся VIP.)*"
    )
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=vip_keyboard(), parse_mode="Markdown")
        except Exception:
            pass
        await event.answer()
    else:
        await event.answer(text, reply_markup=vip_keyboard(), parse_mode="Markdown")

@router.callback_query(F.data == "buy_vip_2d")
async def cb_buy_vip_2d(call: CallbackQuery, current_user: User, session: AsyncSession):
    success, msg = await buy_vip(session, current_user, plan_key="2d")
    await call.answer(msg, show_alert=True)
    if success:
        await show_vip_menu(call, current_user)

@router.callback_query(F.data == "buy_vip_7d")
async def cb_buy_vip_7d(call: CallbackQuery, current_user: User, session: AsyncSession):
    success, msg = await buy_vip(session, current_user, plan_key="7d")
    await call.answer(msg, show_alert=True)
    if success:
        await show_vip_menu(call, current_user)

@router.callback_query(F.data == "buy_vip_28d")
async def cb_buy_vip_28d(call: CallbackQuery, current_user: User, session: AsyncSession):
    success, msg = await buy_vip(session, current_user, plan_key="28d")
    await call.answer(msg, show_alert=True)
    if success:
        await show_vip_menu(call, current_user)
