from datetime import datetime, timedelta
from typing import Sequence
from sqlalchemy import select, desc
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User, UserBase, UserArmy
from core.config import settings
from database.crud.army_crud import lock_army_player

async def get_user(session: AsyncSession, telegram_id: int) -> User | None:
    stmt = (
        select(User)
        .options(selectinload(User.base), selectinload(User.army))
        .where(User.telegram_id == telegram_id)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()

async def get_or_create_user(
    session: AsyncSession,
    telegram_id: int,
    username: str | None = None,
    full_name: str = "Warrior"
) -> User:
    user = await get_user(session, telegram_id)
    if user:
        # Update metadata if changed
        if user.username != username or user.full_name != full_name:
            user.username = username
            user.full_name = full_name
            user.last_active_at = datetime.utcnow()
            await session.commit()
        return user

    # Create new User, Base, and Army
    new_user = User(
        telegram_id=telegram_id,
        username=username,
        full_name=full_name,
        gold_coins=settings.STARTING_GOLD,
        diamonds=settings.STARTING_DIAMONDS,
        membership_tier="FREE",
        created_at=datetime.utcnow(),
        last_active_at=datetime.utcnow()
    )
    session.add(new_user)
    await session.flush()

    new_base = UserBase(
        user_id=telegram_id,
        hq_level=1,
        wall_level=1,
        wall_hp=500,
        max_wall_hp=500,
        defense_turret_level=1,
        defense_power=100,
        collector_level=1,
        last_collected_at=datetime.utcnow()
    )
    session.add(new_base)

    new_army = UserArmy(
        user_id=telegram_id,
        infantry_count=10,
        archer_count=5,
        siege_count=0,
        barracks_level=1
    )
    session.add(new_army)

    await session.commit()
    return await get_user(session, telegram_id)

async def update_balance(
    session: AsyncSession,
    user_id: int,
    gold_delta: int = 0,
    diamond_delta: int = 0
) -> bool:
    user = await get_user(session, user_id)
    if not user:
        return False
    user = await lock_army_player(session, user)
    if user.gold_coins + gold_delta < 0 or user.diamonds + diamond_delta < 0:
        return False
    user.gold_coins += gold_delta
    user.diamonds += diamond_delta
    await session.commit()
    return True

async def claim_daily_reward(session: AsyncSession, user: User, *, commit: bool = True, streak_day: int = 1) -> tuple[bool, int, int, str]:
    if commit:
        user = await lock_army_player(session, user)
    now = datetime.utcnow()
    if user.daily_claimed_at and (now - user.daily_claimed_at) < timedelta(hours=24):
        remaining = timedelta(hours=24) - (now - user.daily_claimed_at)
        hours, remainder = divmod(int(remaining.total_seconds()), 3600)
        minutes, _ = divmod(remainder, 60)
        return False, 0, 0, f"Награда будет доступна через {hours} ч {minutes} мин"

    # Original seven-day Piko rewards, with VIP doubling currency.
    rewards = ((500, 0), (1000, 2), (2500, 5), (5000, 10),
               (10000, 15), (20000, 25), (50000, 50))
    if not 1 <= streak_day <= 7:
        raise ValueError("Invalid streak day")
    base_gold, base_diamonds = rewards[streak_day - 1]
    gold = base_gold * (2 if user.is_vip else 1)
    diamonds = base_diamonds * (2 if user.is_vip else 1)
    if streak_day == 7:
        now_shield = user.base.shield_until
        user.base.shield_until = max(now, now_shield) + timedelta(hours=12) if now_shield else now + timedelta(hours=12)

    user.gold_coins += gold
    user.diamonds += diamonds
    user.daily_claimed_at = now
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, gold, diamonds, f"День {streak_day}: получено {gold} золота и {diamonds} алмазов!" + (" Щит на 12 часов активирован." if streak_day == 7 else "")

VIP_PLANS = {
    "2d": {"days": 2, "cost": 100, "label": "2-Day VIP Pass"},
    "7d": {"days": 7, "cost": 300, "label": "7-Day Imperial VIP"},
    "28d": {"days": 28, "cost": 1000, "label": "28-Day Sovereign VIP Crown"}
}

async def buy_vip(session: AsyncSession, user: User, plan_key: str = "2d", *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    plan_key = plan_key.lower()
    if plan_key not in VIP_PLANS:
        return False, "Неизвестный тариф VIP."
    
    plan = VIP_PLANS[plan_key]
    cost = plan["cost"]
    days = plan["days"]
    label = plan["label"]

    if user.diamonds < cost:
        return False, f"Недостаточно алмазов! Стоимость: {cost} 💎. У тебя {user.diamonds} 💎."

    user.diamonds -= cost
    now = datetime.utcnow()
    
    # Stack time if already VIP, otherwise set from now
    if user.is_vip and user.membership_expires_at and user.membership_expires_at > now:
        user.membership_expires_at = user.membership_expires_at + timedelta(days=days)
    else:
        user.membership_expires_at = now + timedelta(days=days)

    user.membership_tier = "VIP"
    if commit:
        await session.commit()
    else:
        await session.flush()
    
    remaining_days = max(1, (user.membership_expires_at - now).days)
    return True, f"👑 VIP активирован на {days} дн.! Осталось: {remaining_days} дн."

async def get_top_richest(session: AsyncSession, limit: int = 10) -> Sequence[User]:
    stmt = select(User).order_by(desc(User.gold_coins)).limit(limit)
    res = await session.execute(stmt)
    return res.scalars().all()
