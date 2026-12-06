"""Server-only item grants. No public mint endpoint."""
from uuid import uuid4
from sqlalchemy import func, select
from database.models.market import MarketEscrow, OwnedItem
from database.crud.market_crud import ALLOWED_ITEM_TYPES
from database.crud.army_crud import lock_army_player


async def inventory_summary(db, owner_id):
    query = (
        select(OwnedItem.item_type, func.count(OwnedItem.id), func.count(MarketEscrow.item_id))
        .outerjoin(MarketEscrow, MarketEscrow.item_id == OwnedItem.id)
        .where(OwnedItem.owner_id == owner_id)
        .group_by(OwnedItem.item_type)
        .order_by(OwnedItem.item_type)
    )
    return [
        {"type": item_type, "available": total - reserved, "reserved": reserved}
        for item_type, total, reserved in (await db.execute(query)).all()
    ]


async def grant_item(db, player, item_type, grant_key):
    if item_type not in ALLOWED_ITEM_TYPES or not isinstance(grant_key, str) or not 1 <= len(grant_key) <= 128:
        raise ValueError("Invalid grant")
    player = await lock_army_player(db, player)
    existing = (await db.execute(select(OwnedItem).where(OwnedItem.grant_key == grant_key))).scalar_one_or_none()
    if existing:
        if existing.item_type != item_type:
            raise ValueError("Grant conflict")
        return existing.id
    item = OwnedItem(id=str(uuid4()), owner_id=player.telegram_id, item_type=item_type, grant_key=grant_key)
    db.add(item)
    await db.flush()
    return item.id
