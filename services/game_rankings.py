"""One read-only, privacy-safe ranking for both bots and both Mini Apps.

Only explicitly registered canonical characters appear. Platform sender IDs,
internal negative VK identifiers and player account UUIDs are never returned.
"""
from sqlalchemy import select
from database.models.user import User
from database.models.base import UserBase
from database.models.army import UserArmy
from database.models.platform_identity import PlayerAccount


async def top_characters(db, mode: str = "gold", limit: int = 20):
    if mode not in ("gold", "army", "castle") or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Invalid leaderboard selection")
    scores = {
        "gold": User.gold_coins,
        "army": (UserArmy.infantry_count * 5
                 + UserArmy.archer_count * 12 + UserArmy.siege_count * 50),
        "castle": UserBase.hq_level,
    }
    metric = scores[mode]
    rows = (await db.execute(
        select(User.full_name, metric.label("score"))
        .join(PlayerAccount, PlayerAccount.legacy_telegram_id == User.telegram_id)
        .join(UserBase, UserBase.user_id == User.telegram_id)
        .join(UserArmy, UserArmy.user_id == User.telegram_id)
        .order_by(metric.desc(), PlayerAccount.id.asc()).limit(limit)
    )).all()
    return [{"rank": index, "name": name[:80], "score": int(score)}
            for index, (name, score) in enumerate(rows, start=1)]
