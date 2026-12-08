import asyncio
import html
import json
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from core.database import AsyncSessionLocal
from core.config import settings
from core.logger import logger
from database.models import UserBase
from database.models.platform_identity import PlayerAccount, PlatformIdentity, GameplayReceipt
from services.platform_accounts import digest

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


def alert_receipt_id(account_id: str, shield_until_iso: str, threshold_tag: str) -> str:
    """Stable across restarts and processes, tied to the exact shield expiry."""
    return str(uuid5(NAMESPACE_URL,
        f"prestol:telegram:shield-notice:{account_id}:{shield_until_iso}:{threshold_tag}"))


async def reserve_shield_alert(account_id: str, shield_until_iso: str,
                               threshold_tag: str) -> bool:
    """Atomically claim a single notification in existing PostgreSQL receipts.

    PlayerAccount row lock serializes claims by separate polling processes.
    Reserve before the network request: an uncertain network response cannot
    safely be treated as a failure and resent to the player.
    """
    claim_id = alert_receipt_id(account_id, shield_until_iso, threshold_tag)
    async with AsyncSessionLocal.begin() as db:
        account = (await db.execute(select(PlayerAccount).where(
            PlayerAccount.id == account_id).with_for_update())).scalar_one_or_none()
        if account is None:
            return False
        if await db.get(GameplayReceipt, (account_id, claim_id)) is not None:
            return False
        db.add(GameplayReceipt(
            account_id=account_id,
            request_id=claim_id,
            payload_hash=digest(f"shield-notice:{shield_until_iso}:{threshold_tag}"),
            response_json=json.dumps({
                "kind": "telegram_shield_notice",
                "shield_until": shield_until_iso,
                "threshold": threshold_tag,
                "status": "reserved"
            }),
            created_at=datetime.utcnow(),
        ))
        await db.flush()
    return True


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
                identity = (await session.execute(
                    select(PlatformIdentity.account_id, PlatformIdentity.external_id)
                    .join(PlayerAccount, PlayerAccount.id == PlatformIdentity.account_id)
                    .where(PlayerAccount.legacy_telegram_id == user.telegram_id,
                           PlatformIdentity.platform == "telegram")
                )).one_or_none()
                # Never send a Telegram notification to a synthetic VK ID.
                if identity is None:
                    continue
                account_id, user_id = identity
                gold_at_risk = int(user.gold_coins * 0.70)
                user_name = user.full_name or "Правитель"

                # Most urgent threshold first, once per window in this process.
                targets = [(300, "5m"), (1800, "30m"),
                           (7200, "2h"), (21600, "6h")]

                for threshold_seconds, tag in targets:
                    # Do not announce "6 hours remaining" when only 3 hours
                    # remain, nor replay old thresholds after a service restart.
                    # 45-second poll gives repeated opportunities in this
                    # 3-minute crossing window (even for 5-minute warning).
                    if not threshold_seconds - 180 < rem_seconds <= threshold_seconds:
                        continue
                    if not await reserve_shield_alert(account_id, shield_iso, tag):
                        break
                    try:
                        await bot.send_message(
                            chat_id=user_id,
                            text=format_shield_alert(tag, user_name, gold_at_risk),
                            reply_markup=get_shield_alert_keyboard(),
                            parse_mode="HTML"
                        )
                        logger.info("Sent %s shield expiry notice to Telegram user %s",
                                    tag, user_id)
                    except TelegramAPIError as tg_err:
                        # Claim deliberately remains recorded: Telegram may
                        # deliver a message even if the response is uncertain.
                        logger.warning("Telegram shield notice failed (%s): %s",
                                       tag, type(tg_err).__name__)
                    except Exception as exc:
                        logger.error("Shield notice send error (%s): %s",
                                     tag, type(exc).__name__)
                    break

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
