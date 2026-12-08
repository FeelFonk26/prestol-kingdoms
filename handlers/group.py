import random
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, ChatMemberUpdated
from aiogram.filters import Command, ChatMemberUpdatedFilter, JOIN_TRANSITION
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User
from database.crud.user_crud import claim_daily_reward
from core.config import settings

router = Router(name="group")

# In-memory active drops per chat: chat_id -> amount
active_chat_drops: dict[int, int] = {}

# Daily Claim Handler
@router.message(Command("daily"))
@router.message(F.text == "🎁 Daily")
async def cmd_daily(message: Message, current_user: User, session: AsyncSession):
    success, gold, diamonds, text = await claim_daily_reward(session, current_user)
    if success:
        await message.answer(
            f"🎁 **Ежедневная награда получена!** 🎉\n\n"
            f"• 🪙 **+{gold:,} золота**\n"
            f"• 💎 **+{diamonds} алмазов**\n\n"
            f"Возвращайся завтра за следующей наградой!",
            parse_mode="Markdown"
        )
    else:
        await message.answer(
            f"⏳ Сегодня награда уже получена!\n"
            f"Следующая награда через **{text}** .",
            parse_mode="Markdown"
        )

@router.callback_query(F.data == "claim_daily")
async def cb_claim_daily(call: CallbackQuery, current_user: User, session: AsyncSession):
    success, gold, diamonds, text = await claim_daily_reward(session, current_user)
    if success:
        await call.answer(
            f"🎁 Награда получена! +{gold} золота, +{diamonds} алмазов!",
            show_alert=True
        )
    else:
        await call.answer(
            f"⏳ Награда уже получена. Осталось: {text}",
            show_alert=True
        )

# Group Welcome
@router.chat_member(ChatMemberUpdatedFilter(JOIN_TRANSITION))
async def welcome_new_member(event: ChatMemberUpdated):
    new_user = event.new_chat_member.user
    if new_user.is_bot:
        return
    welcome_text = (
        f"👋 Добро пожаловать, [{new_user.full_name}](tg://user?id={new_user.id}) в ПРЕСТОЛ!\n\n"
        f"🏰 Строй крепость, собирай войска и сражайся за престол!\n"
        f"Отправь `/start` или `/help`, чтобы начать игру."
    )
    await event.answer(welcome_text, parse_mode="Markdown")

# Random Group Coin Drops & Chat Engagement
@router.message(F.chat.type.in_({"group", "supergroup"}))
async def group_chat_engagement(message: Message, session: AsyncSession):
    # Legacy in-memory drops are not safe for shared PostgreSQL economy.
    # Keep group engagement disabled until rewards get durable idempotency.
    if settings.ENABLE_PLATFORM_AUTH:
        return
    if not message.from_user or message.from_user.is_bot:
        return

    chat_id = message.chat.id
    
    # 2.5% chance per message to spawn a Lucky Treasure Drop in the group!
    if chat_id not in active_chat_drops and random.random() < 0.025:
        drop_amount = random.randint(150, 600)
        active_chat_drops[chat_id] = drop_amount

        drop_keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=f"🎁 Забрать сокровище ({drop_amount} 🪙)!",
                        callback_data=f"claim_drop_{chat_id}_{drop_amount}"
                    )
                ]
            ]
        )

        await message.answer(
            "💎✨ **В ЧАТЕ ПОЯВИЛСЯ СУНДУК С СОКРОВИЩАМИ!** ✨💎\n\n"
            f"В сундуке **{drop_amount:,} золота** !\n"
            "Успей забрать первым!",
            reply_markup=drop_keyboard,
            parse_mode="Markdown"
        )

@router.callback_query(F.data.startswith("claim_drop_"))
async def cb_claim_drop(call: CallbackQuery, current_user: User, session: AsyncSession):
    if settings.ENABLE_PLATFORM_AUTH:
        await call.answer("🎁 Групповые сундуки временно недоступны.", show_alert=True)
        return
    parts = call.data.split("_")
    chat_id = int(parts[2])
    drop_amount = int(parts[3])

    if chat_id in active_chat_drops:
        del active_chat_drops[chat_id]
        current_user.gold_coins += drop_amount
        await session.commit()

        await call.message.edit_text(
            f"🎉 [{call.from_user.full_name}](tg://user?id={call.from_user.id}) первым забрал **{drop_amount:,} 🪙 золота**! 💰",
            parse_mode="Markdown"
        )
        await call.answer("💰 Сундук твой!", show_alert=True)
    else:
        await call.answer("⚡ Поздно! Сундук уже забрали.", show_alert=True)
