"""Ownership-backed marketplace. Legacy listings without escrow are never redeemable."""
from sqlalchemy import select, desc, update
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import User, MarketItem
from database.models.market import OwnedItem, MarketEscrow
from database.crud.army_crud import lock_players

ALLOWED_ITEM_TYPES = {
    "SHIELD": "🛡️ 12-Hour Base Shield",
    "TROOP_CRATE": "📦 Mystery Troop Crate (100-250 Troops)",
    "WALL_REPAIR": "🧱 Wall Reinforcement (+500 HP)",
    "RESOURCE_PACK": "💰 Treasure Chest (+25,000 Gold)",
}


def _postgres(session):
    return session.get_bind().dialect.name == "postgresql"


async def get_active_listings(session: AsyncSession, limit: int = 10):
    stmt = (
        select(MarketItem)
        .join(MarketEscrow, MarketEscrow.listing_id == MarketItem.id)
        .join(OwnedItem, OwnedItem.id == MarketEscrow.item_id)
        .options(selectinload(MarketItem.seller))
        .where(MarketItem.is_active.is_(True),
               OwnedItem.owner_id == MarketItem.seller_id,
               OwnedItem.item_type == MarketItem.item_type)
        .order_by(desc(MarketItem.created_at), desc(MarketItem.id))
        .limit(max(1, min(limit, 100)))
    )
    return (await session.execute(stmt)).scalars().all()


async def create_market_listing(session: AsyncSession, user: User, item_type: str,
                                currency: str, price: int, *, commit: bool = True) -> tuple[bool, str]:
    if not _postgres(session):
        return False, "Для безопасной торговли требуется PostgreSQL."
    if item_type not in ALLOWED_ITEM_TYPES or currency not in ("GOLD", "DIAMOND"):
        return False, "Неизвестный предмет или валюта."
    if type(price) is not int or not 1 <= price <= 1_000_000_000:
        return False, "Цена должна быть от 1 до 1 000 000 000."
    try:
        seller = (await lock_players(session, user))[0]
        if currency == "DIAMOND" and not seller.is_vip:
            return False, "Торговля за алмазы доступна только VIP."
        available = (await session.execute(
            select(OwnedItem)
            .outerjoin(MarketEscrow, MarketEscrow.item_id == OwnedItem.id)
            .where(OwnedItem.owner_id == seller.telegram_id,
                   OwnedItem.item_type == item_type, MarketEscrow.item_id.is_(None))
            .order_by(OwnedItem.id).with_for_update(of=OwnedItem, skip_locked=True)
            .limit(1)
        )).scalar_one_or_none()
        if available is None:
            return False, "Нет свободного предмета этого типа в инвентаре."
        listing = MarketItem(seller_id=seller.telegram_id, item_type=item_type,
                             item_name=ALLOWED_ITEM_TYPES[item_type],
                             currency=currency, price=price, quantity=1, is_active=True)
        session.add(listing)
        await session.flush()
        session.add(MarketEscrow(listing_id=listing.id, item_id=available.id))
        if commit:
            await session.commit()
        else:
            await session.flush()
        return True, f"Предмет выставлен на рынок: объявление #{listing.id}."
    except Exception:
        await session.rollback()
        raise


async def buy_market_item(session: AsyncSession, buyer: User,
                          listing_id: int, *, commit: bool = True) -> tuple[bool, str]:
    if not _postgres(session):
        return False, "Для безопасной торговли требуется PostgreSQL."
    if type(listing_id) is not int or listing_id <= 0:
        return False, "Некорректное объявление."
    try:
        # Lock users in stable ID order BEFORE the listing. This matches other
        # game actions and avoids buyer/seller cross-purchase deadlocks.
        candidate_seller_id = (await session.execute(
            select(MarketItem.seller_id).where(MarketItem.id == listing_id)
        )).scalar_one_or_none()
        if candidate_seller_id is None:
            return False, "Объявление недоступно."
        if candidate_seller_id == buyer.telegram_id:
            return False, "Нельзя покупать собственный предмет."
        seller = await session.get(User, candidate_seller_id)
        if seller is None:
            return False, "Продавец недоступен."
        locked_buyer, locked_seller = await lock_players(session, buyer, seller)
        listing = (await session.execute(
            select(MarketItem).where(MarketItem.id == listing_id)
            .execution_options(populate_existing=True).with_for_update()
        )).scalar_one_or_none()
        if listing is None or not listing.is_active:
            return False, "Объявление недоступно."
        if listing.seller_id != locked_seller.telegram_id:
            return False, "Продавец объявления изменился."
        if listing.seller_id == buyer.telegram_id:
            return False, "Нельзя покупать собственный предмет."
        if (listing.item_type not in ALLOWED_ITEM_TYPES or
                listing.currency not in ("GOLD", "DIAMOND") or
                listing.price <= 0 or listing.quantity != 1):
            return False, "Некорректное предложение."
        escrow = await session.get(MarketEscrow, listing.id)
        if escrow is None:
            return False, "Предложение не подтверждено инвентарём."
        owned = await session.get(OwnedItem, escrow.item_id)
        if (owned is None or owned.owner_id != listing.seller_id or
                owned.item_type != listing.item_type):
            return False, "Предмет продавца не подтверждён."
        field = "gold_coins" if listing.currency == "GOLD" else "diamonds"
        if getattr(locked_buyer, field) < listing.price:
            return False, "Недостаточно средств."
        setattr(locked_buyer, field, getattr(locked_buyer, field) - listing.price)
        setattr(locked_seller, field, getattr(locked_seller, field) + listing.price)
        # Conditional transfer also guards against an out-of-band inventory change.
        transfer = await session.execute(
            update(OwnedItem).where(
                OwnedItem.id == escrow.item_id,
                OwnedItem.owner_id == locked_seller.telegram_id,
                OwnedItem.item_type == listing.item_type,
            ).values(owner_id=locked_buyer.telegram_id)
        )
        if transfer.rowcount != 1:
            # A caller-owned transaction must abort all pending currency changes.
            if not commit:
                raise ValueError("Ownership changed during purchase")
            await session.rollback()
            return False, "Предмет изменился во время покупки. Попробуйте позже."
        listing.is_active = False
        await session.delete(escrow)
        if commit:
            await session.commit()
        else:
            await session.flush()
        return True, "Покупка завершена. Предмет добавлен в инвентарь."
    except Exception:
        await session.rollback()
        raise


async def cancel_market_listing(session: AsyncSession, seller: User,
                                listing_id: int, *, commit: bool = True) -> tuple[bool, str]:
    if not _postgres(session):
        return False, "Для безопасной торговли требуется PostgreSQL."
    if type(listing_id) is not int or listing_id <= 0:
        return False, "Некорректное объявление."
    try:
        await lock_players(session, seller)
        listing = (await session.execute(
            select(MarketItem).where(MarketItem.id == listing_id)
            .execution_options(populate_existing=True).with_for_update()
        )).scalar_one_or_none()
        if listing is None or not listing.is_active:
            return False, "Объявление уже закрыто."
        if listing.seller_id != seller.telegram_id:
            return False, "Это не ваше объявление."
        escrow = await session.get(MarketEscrow, listing.id)
        if escrow is None:
            return False, "Нельзя отменить неподтверждённое объявление."
        owned = await session.get(OwnedItem, escrow.item_id)
        if owned is None or owned.owner_id != seller.telegram_id:
            return False, "Владение предметом не подтверждено."
        listing.is_active = False
        await session.delete(escrow)
        if commit:
            await session.commit()
        else:
            await session.flush()
        return True, "Продажа отменена, предмет снова доступен."
    except Exception:
        await session.rollback()
        raise
