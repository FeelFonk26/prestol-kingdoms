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
    "siege": {"cost": 250, "name": "Siege Catapults 🛡️", "power": 50},
}

async def train_troops(session: AsyncSession, user: User, troop_type: str, amount: int, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    if troop_type not in TROOP_PRICES:
        return False, "Invalid troop type! Options: infantry, archer, siege"
    
    if type(amount) is not int or amount <= 0 or amount > 1000:
        return False, "Please specify a valid troop amount (1 to 1000)."
    
    army = user.army
    # Max troop limit determined by Barracks level
    max_capacity = army.barracks_level * 150
    if army.total_troops + amount > max_capacity:
        return False, f"Barracks capacity full! ({army.total_troops}/{max_capacity}). Upgrade your Barracks first."
    
    unit_cost = TROOP_PRICES[troop_type]["cost"]
    total_cost = unit_cost * amount
    
    if user.gold_coins < total_cost:
        return False, f"Not enough Gold Coins! Training {amount} {TROOP_PRICES[troop_type]['name']} costs {total_cost:,} 🪙 (You have: {user.gold_coins:,} 🪙)."
    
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
    return True, f"✅ Successfully trained {amount} {TROOP_PRICES[troop_type]['name']} for {total_cost:,} 🪙! Army Power increased to {army.total_attack_power} 💥."

async def upgrade_barracks(session: AsyncSession, user: User, *, commit: bool = True) -> tuple[bool, str]:
    if commit:
        user = await lock_army_player(session, user)
    army = user.army
    cost = army.barracks_level * 2000
    if user.gold_coins < cost:
        return False, f"Need {cost:,} 🪙 Gold Coins to upgrade Barracks to Lv.{army.barracks_level + 1}!"
    
    user.gold_coins -= cost
    army.barracks_level += 1
    new_capacity = army.barracks_level * 150
    if commit:
        await session.commit()
    else:
        await session.flush()
    return True, f"⛺ Barracks upgraded to Level {army.barracks_level}! New maximum troop capacity: {new_capacity} units."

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
