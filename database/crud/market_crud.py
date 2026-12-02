from datetime import datetime, timedelta
from typing import Sequence
from sqlalchemy import select, desc
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User, MarketItem
from database.crud.army_crud import lock_players

ALLOWED_ITEM_TYPES = {
    "SHIELD": "🛡️ 12-Hour Base Shield",
    "TROOP_CRATE": "📦 Mystery Troop Crate (100-250 Troops)",
    "WALL_REPAIR": "🧱 Wall Reinforcement (+500 HP)",
    "RESOURCE_PACK": "💰 Treasure Chest (+25,000 Gold)",
}

async def get_active_listings(session: AsyncSession, limit: int = 10) -> Sequence[MarketItem]:
    stmt = (
        select(MarketItem)
        .options(selectinload(MarketItem.seller))
        .where(MarketItem.is_active == True)
        .order_by(desc(MarketItem.created_at))
        .limit(limit)
    )
    res = await session.execute(stmt)
    return res.scalars().all()

async def create_market_listing(
    session: AsyncSession,
    user: User,
    item_type: str,
    currency: str,
    price: int
) -> tuple[bool, str]:
    # No owned-item inventory exists yet. Never mint goods through listings.
    return False, "Продажа временно недоступна: требуется подтверждение владения предметом."


async def buy_market_item(session: AsyncSession, buyer: User, listing_id: int) -> tuple[bool, str]:
    stmt = (
        select(MarketItem)
        .options(selectinload(MarketItem.seller))
        .where(MarketItem.id == listing_id, MarketItem.is_active == True)
    )
    if session.get_bind().dialect.name != "postgresql":
        return False, "Для безопасной торговли требуется PostgreSQL."
    stmt = stmt.execution_options(populate_existing=True).with_for_update()
    res = await session.execute(stmt)
    item = res.scalar_one_or_none()
    
    if not item:
        return False, "Item not found or already purchased!"
    
    if item.seller_id == buyer.telegram_id:
        return False, "You cannot buy your own listed item!"
    
    if item.seller is None or item.price <= 0 or item.currency not in ("GOLD", "DIAMOND"):
        return False, "Некорректное предложение."
    # Legacy listings have no ownership proof or escrow. Do not redeem them.
    return False, "Предложение не подтверждено инвентарём."
