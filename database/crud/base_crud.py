from datetime import datetime, timedelta
from typing import Sequence
from sqlalchemy import select, desc
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User, UserBase
from core.config import settings
from database.crud.army_crud import lock_army_player

async def get_base(session: AsyncSession, user_id: int) -> UserBase | None:
    stmt = select(UserBase).options(selectinload(UserBase.user)).where(UserBase.user_id == user_id)
    res = await session.execute(stmt)
    return res.scalar_one_or_none()

async def upgrade_hq(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    if not base:
        return False, "Крепость не найдена."
    
    cost = base.hq_level * 1500
    if user.gold_coins < cost:
        return False, f"Для улучшения цитадели до уровня {base.hq_level + 1} нужно {cost:,} 🪙 золота."
    
    user.gold_coins -= cost
    base.hq_level += 1
    # Upgrade raises max wall and defense
    base.max_wall_hp += 250
    base.wall_hp = base.max_wall_hp
    base.defense_power += 50
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"🏰 Цитадель улучшена до уровня {base.hq_level}! Прочность стены: {base.max_wall_hp}, защита: {base.defense_power}."

async def upgrade_wall(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    cost = base.wall_level * 1000
    if user.gold_coins < cost:
        return False, f"Для улучшения стены до уровня {base.wall_level + 1} нужно {cost:,} 🪙 золота."
    
    user.gold_coins -= cost
    base.wall_level += 1
    base.max_wall_hp += 300
    base.wall_hp = base.max_wall_hp
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"🧱 Стена улучшена до уровня {base.wall_level}! Прочность восстановлена до {base.max_wall_hp}."

async def repair_wall(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    if base.wall_hp >= base.max_wall_hp:
        return False, "Стена уже полностью восстановлена."
    
    missing_hp = base.max_wall_hp - base.wall_hp
    cost = int(missing_hp * 0.5)  # 0.5 gold per HP
    if user.gold_coins < cost:
        return False, f"Для ремонта стены нужно {cost:,} 🪙 золота (потеряно {missing_hp} прочности)."
    
    user.gold_coins -= cost
    base.wall_hp = base.max_wall_hp
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"🛠️ Стена восстановлена до {base.max_wall_hp}! (-{cost:,} 🪙)"

async def upgrade_turret(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    cost = base.defense_turret_level * 1200
    if user.gold_coins < cost:
        return False, f"Для улучшения башен нужно {cost:,} 🪙 золота."
    
    user.gold_coins -= cost
    base.defense_turret_level += 1
    base.defense_power += 75
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"🗼 Башни улучшены до уровня {base.defense_turret_level}! Защита: {base.defense_power}."

async def upgrade_mine(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    if not base:
        return False, "Крепость не найдена."
    cost = base.collector_level * 1000
    if user.gold_coins < cost:
        return False, f"Для улучшения шахты до уровня {base.collector_level + 1} нужно {cost:,} 🪙 золота."
    
    user.gold_coins -= cost
    base.collector_level += 1
    if commit:
        await session.commit()
    else:
        await session.flush()
    prod = base.collector_level * 5
    vip_prod = int(prod * 1.5)
    return True, f"⛏️ Шахта улучшена до уровня {base.collector_level}! Добыча: ~{prod} 🪙/мин (VIP: ~{vip_prod} 🪙/мин)."

async def collect_mine(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, int, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    now = datetime.utcnow()
    diff_minutes = int((now - base.last_collected_at).total_seconds() / 60)
    
    # 5 gold per minute per collector level, max 8 hours capacity (480 mins)
    capped_minutes = min(diff_minutes, 480)
    if capped_minutes < 5:
        return False, 0, "Шахта пуста. Подожди не менее 5 минут."
    
    amount = capped_minutes * (5 * base.collector_level)
    if user.is_vip:
        amount = int(amount * 1.5)  # 50% boost for VIP
    
    user.gold_coins += amount
    base.last_collected_at = now
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, amount, f"⛏️ Собрано {amount:,} 🪙 золота за {capped_minutes} мин."

async def activate_shield(session: AsyncSession, user: User, hours: int = 12, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    base = user.base
    cost = settings.SHIELD_COST_DIAMONDS
    if user.diamonds < cost:
        return False, f"Щит стоит {cost} 💎. У тебя {user.diamonds} 💎."
    
    now = datetime.utcnow()
    current_shield = base.shield_until if base.shield_until and base.shield_until > now else now
    base.shield_until = current_shield + timedelta(hours=hours)
    user.diamonds -= cost
    if commit:
        await session.commit()
    else:
        await session.flush()
    
    diff = base.shield_until - now
    total_hours = int(diff.total_seconds() / 3600)
    return True, f"🛡️ Щит активирован! Крепость защищена на {total_hours} ч."

async def get_top_bases(session: AsyncSession, limit: int = 10) -> Sequence[UserBase]:
    stmt = select(UserBase).options(selectinload(UserBase.user)).order_by(desc(UserBase.hq_level), desc(UserBase.defense_power)).limit(limit)
    res = await session.execute(stmt)
    return res.scalars().all()
