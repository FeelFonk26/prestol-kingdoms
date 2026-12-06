from typing import Sequence
from sqlalchemy import select, desc
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User, UserArmy

async def lock_players(session, *players):
    if session.get_bind().dialect.name != "postgresql":
        return players
    ids = sorted({player.telegram_id for player in players})
    with session.no_autoflush:
        result = await session.execute(select(User).where(User.telegram_id.in_(ids))
            .order_by(User.telegram_id).options(selectinload(User.army), selectinload(User.base))
            .execution_options(populate_existing=True).with_for_update())
        by_id = {player.telegram_id: player for player in result.scalars()}
    return tuple(by_id[player.telegram_id] for player in players)


async def lock_army_player(session, user):
    return (await lock_players(session, user))[0]


TROOP_PRICES = {
    "infantry": {"cost": 20, "name": "Infantry ⚔️", "power": 5},
    "archer": {"cost": 50, "name": "Archers 🏹", "power": 12},
    "siege": {"cost": 250, "name": "Осадные катапульты 🛡️", "power": 50},
}

async def train_troops(session: AsyncSession, user: User, troop_type: str, amount: int, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    if troop_type not in TROOP_PRICES:
        return False, "Неизвестный тип войск."
    
    if type(amount) is not int or amount <= 0 or amount > 1000:
        return False, "Укажи количество воинов от 1 до 1000."
    
    army = user.army
    # Max troop limit determined by Barracks level
    max_capacity = army.barracks_level * 150
    if army.total_troops + amount > max_capacity:
        return False, f"Казармы заполнены ({army.total_troops}/{max_capacity}). Улучши казармы."
    
    unit_cost = TROOP_PRICES[troop_type]["cost"]
    total_cost = unit_cost * amount
    
    if user.gold_coins < total_cost:
        return False, f"Недостаточно золота! Обучение {amount} воинов стоит {total_cost:,} 🪙 (у тебя {user.gold_coins:,} 🪙)."
    
    user.gold_coins -= total_cost
    if troop_type == "infantry":
        army.infantry_count += amount
    elif troop_type == "archer":
        army.archer_count += amount
    elif troop_type == "siege":
        army.siege_count += amount
        
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"Обучено {amount} воинов за {total_cost:,} 🪙! Сила армии: {army.total_attack_power}."

async def upgrade_barracks(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    army = user.army
    cost = army.barracks_level * 2000
    if user.gold_coins < cost:
        return False, f"Для улучшения казарм до уровня {army.barracks_level + 1} нужно {cost:,} 🪙 золота."
    
    user.gold_coins -= cost
    army.barracks_level += 1
    new_capacity = army.barracks_level * 150
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"⛺ Казармы улучшены до уровня {army.barracks_level}! Вместимость: {new_capacity} воинов."

async def get_top_armies(session: AsyncSession, limit: int = 10) -> Sequence[UserArmy]:
    # Custom ordering based on attack power
    stmt = (
        select(UserArmy)
        .options(selectinload(UserArmy.user))
        .order_by(desc(UserArmy.infantry_count * 5 + UserArmy.archer_count * 12 + UserArmy.siege_count * 50))
        .limit(limit)
    )
    res = await session.execute(stmt)
    return res.scalars().all()
