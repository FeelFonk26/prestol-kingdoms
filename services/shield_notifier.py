import asyncio
import html
from datetime import datetime
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from core.database import AsyncSessionLocal
from core.config import settings
from core.logger import logger
from database.models import UserBase
from database.models.platform_identity import PlayerAccount, PlatformIdentity

# In-memory tracking of sent alert thresholds: set of (user_id, shield_until_iso, threshold_tag)
_sent_shield_alerts = set()

def get_shield_alert_keyboard() -> InlineKeyboardMarkup:
    """Only action buttons needed to inspect or protect the fortress."""
    buttons = [
        [
            InlineKeyboardButton(text="🛡️ Продлить щит (10 💎)", callback_data="base_shield"),
            InlineKeyboardButton(text="🏰 Крепость", callback_data="view_base")
        ],
        [
            InlineKeyboardButton(text="🎮 Открыть крепость в игре",
                                 web_app=WebAppInfo(url=settings.MINI_APP_URL))
        ]
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def format_shield_alert(tag: str, user_name: str, gold_at_risk: int) -> str:
    """HTML-safe Russian shield notifications for all four expiry windows."""
    name = html.escape(user_name or "Правитель")
    gold = f"{gold_at_risk:,}".replace(",", " ")
    if tag == "5m":
        return (
            "🚨 <b>Щит крепости: осталось 5 минут!</b>\n\n"
            f"👑 {name}, твоя защита скоро закончится.\n"
            f"⚔️ Соперники смогут атаковать крепость и захватить до <b>{gold} 🪙</b>.\n\n"
            "🛡️ Продли щит или укрепи оборону."
        )
    if tag == "30m":
        return (
            "⚠️ <b>Щит крепости: осталось 30 минут</b>\n\n"
            f"👑 {name}, защита скоро перестанет действовать.\n"
            f"💰 Под угрозой до <b>{gold} 🪙</b> из твоей казны.\n\n"
            "Проверь стены и подготовь защиту королевства."
        )
    if tag == "2h":
        return (
            "🔔 <b>Щит крепости: осталось 2 часа</b>\n\n"
            f"👑 {name}, через два часа закончится защита крепости.\n"
            f"💰 При нападении можно потерять до <b>{gold} 🪙</b>.\n\n"
            "Проверь крепость и при необходимости продли щит."
        )
    if tag == "6h":
        return (
            "🛡️ <b>Щит крепости: осталось 6 часов</b> ⏳\n\n"
            f"👑 {name}, это раннее напоминание о защите королевства.\n\n"
            "Через шесть часов щит перестанет действовать. "
            "Собери золото из шахты и проверь оборону крепости."
        )
    raise ValueError("Unknown shield alert threshold")


async def check_and_send_shield_alerts(bot: Bot) -> None:
    now = datetime.utcnow()
    try:
        async with AsyncSessionLocal() as session:
            stmt = select(UserBase).options(selectinload(UserBase.user)).where(
                UserBase.shield_until.is_not(None),
                UserBase.shield_until > now
            )
            res = await session.execute(stmt)
            bases = res.scalars().all()

            for base in bases:
                user = base.user
                if not user:
                    continue

                diff = base.shield_until - now
                rem_seconds = int(diff.total_seconds())
                shield_iso = base.shield_until.isoformat()
                identity = (await session.execute(select(PlatformIdentity.external_id)
                    .join(PlayerAccount, PlayerAccount.id == PlatformIdentity.account_id)
                    .where(PlayerAccount.legacy_telegram_id == user.telegram_id,
                           PlatformIdentity.platform == "telegram"))).scalar_one_or_none()
                user_id = identity if identity is not None else user.telegram_id
                if user_id <= 0:
                    continue
                gold_at_risk = int(user.gold_coins * 0.70)
                user_name = user.full_name or "Правитель"

                # Most urgent threshold first, once per window in this process.
                targets = [(300, "5m"), (1800, "30m"),
                           (7200, "2h"), (21600, "6h")]

                for threshold_seconds, tag in targets:
                    alert_key = (user_id, shield_iso, tag)
                    if rem_seconds <= threshold_seconds and alert_key not in _sent_shield_alerts:
                        # Mark as sent immediately to avoid duplicates
                        _sent_shield_alerts.add(alert_key)
                        try:
                            await bot.send_message(
                                chat_id=user_id,
                                text=format_shield_alert(tag, user_name, gold_at_risk),
                                reply_markup=get_shield_alert_keyboard(),
                                parse_mode="HTML"
                            )
                            logger.info(f"Sent {tag} shield expiration alert to user {user_id} ({user_name})")
                        except TelegramAPIError as tg_err:
                            logger.debug(f"Could not send shield alert to user {user_id}: {tg_err}")
                        except Exception as e:
                            logger.error(f"Error sending shield alert to {user_id}: {e}")
                        break  # Only send the most specific trigger for this tick

        # Periodic cleanup of old alert keys
        if len(_sent_shield_alerts) > 10000:
            _sent_shield_alerts.clear()

    except Exception as e:
        logger.error(f"Error in shield expiration notifier loop: {e}")

async def run_shield_expiration_monitor(bot: Bot) -> None:
    logger.info("Starting Citadel Shield Expiration Background Monitor (6h, 2h, 30m, 5m alerts)...")
    while True:
        try:
            await check_and_send_shield_alerts(bot)
        except Exception as e:
            logger.error(f"Unexpected error in shield monitor: {e}")
        await asyncio.sleep(45)  # Check every 45 seconds for precision
