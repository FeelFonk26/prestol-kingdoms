"""Transactional account linking. Call only with server-verified identities.
The caller owns the transaction and must roll back on any exception.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import update, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models.platform_identity import PlayerAccount, PlatformIdentity, LinkChallenge, AuthReplay
from database.models.user import User


class AccountConflict(ValueError):
    """Both platforms already own different characters; never merge silently."""


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def validate_identity(platform: str, external_id: int):
    if platform not in ("telegram", "vk") or type(external_id) is not int or not 0 < external_id < 2**63:
        raise ValueError("Invalid platform identity")


async def resolve_account(session: AsyncSession, platform: str, external_id: int) -> PlayerAccount:
    validate_identity(platform, external_id)
    legacy_key = external_id if platform == "telegram" else -external_id
    identity = await session.get(PlatformIdentity, (platform, external_id))
    if identity:
        account = await session.get(PlayerAccount, identity.account_id)
        if account.legacy_telegram_id is None and await session.get(User, legacy_key):
            account.legacy_telegram_id = legacy_key
            await session.flush()
        return account
    legacy = legacy_key if await session.get(User, legacy_key) else None
    account = PlayerAccount(id=str(uuid4()), legacy_telegram_id=legacy)
    session.add(account)
    await session.flush()
    session.add(PlatformIdentity(platform=platform, external_id=external_id, account_id=account.id))
    await session.flush()
    return account


async def issue_link(session: AsyncSession, source_platform: str, source_id: int, target_platform: str) -> str:
    validate_identity(source_platform, source_id)
    if target_platform not in ("telegram", "vk") or target_platform == source_platform:
        raise ValueError("Invalid target platform")
    account = await resolve_account(session, source_platform, source_id)
    existing_target = (await session.execute(select(PlatformIdentity).where(
        PlatformIdentity.account_id == account.id,
        PlatformIdentity.platform == target_platform
    ))).scalar_one_or_none()
    if existing_target is not None:
        raise ValueError("Target platform already linked")
    token = secrets.token_urlsafe(32)
    session.add(LinkChallenge(token_hash=digest(token), account_id=account.id,
                              target_platform=target_platform, expires_at=now_utc()+timedelta(minutes=5)))
    await session.flush()
    return token


async def consume_link(session: AsyncSession, token: str, platform: str, external_id: int) -> str:
    validate_identity(platform, external_id)
    if not isinstance(token, str) or len(token) != 43:
        raise ValueError("Invalid link token")
    return await consume_link_from_hash(session, digest(token), platform, external_id)


async def consume_link_from_hash(session: AsyncSession, key: str, platform: str, external_id: int) -> str:
    """Internal: consume only a server-held hash from a verified pending chat flow."""
    validate_identity(platform, external_id)
    if not isinstance(key, str) or len(key) != 64:
        raise ValueError("Invalid link hash")
    challenge = await session.get(LinkChallenge, key)
    now = now_utc()
    if not challenge or challenge.target_platform != platform or challenge.consumed_at or challenge.expires_at <= now:
        raise ValueError("Invalid or expired link")
    existing = await session.get(PlatformIdentity, (platform, external_id))
    if existing and existing.account_id != challenge.account_id:
        raise AccountConflict("Existing accounts require manual conflict resolution")
    account = await session.get(PlayerAccount, challenge.account_id)
    target = (await session.execute(select(PlatformIdentity).where(
        PlatformIdentity.account_id == account.id,
        PlatformIdentity.platform == platform
    ))).scalar_one_or_none()
    if target is not None and target.external_id != external_id:
        raise ValueError("Target platform already linked")
    legacy_key = external_id if platform == "telegram" else -external_id
    if await session.get(User, legacy_key):
        if account.legacy_telegram_id not in (None, legacy_key):
            raise AccountConflict("Existing character conflict")
        account.legacy_telegram_id = legacy_key
    result = await session.execute(update(LinkChallenge).where(
        LinkChallenge.token_hash == key, LinkChallenge.consumed_at.is_(None),
        LinkChallenge.expires_at > now, LinkChallenge.target_platform == platform
    ).values(consumed_at=now))
    if result.rowcount != 1:
        raise ValueError("Link already consumed")
    if not existing:
        session.add(PlatformIdentity(platform=platform, external_id=external_id, account_id=account.id))
    await session.flush()
    return account.id


async def claim_verified_auth(session: AsyncSession, platform: str, canonical_signature: str, expires_at: datetime):
    """Use canonical verified signature, not raw query ordering. Unique key rejects replay.
    Freshness must be independently verified by the platform adapter.
    """
    if platform not in ("telegram", "vk") or not canonical_signature or expires_at <= now_utc():
        raise ValueError("Expired or invalid authentication")
    # A signed launch is a short-lived credential, not a one-time transaction.
    # Reloading the Mini App must not lock a legitimate player out. Verification
    # and the five-minute expiry are enforced before this idempotent audit write.
    values = {"fingerprint": digest(platform+":"+canonical_signature), "expires_at": expires_at}
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        raise ValueError("Unsupported auth database")
    await session.execute(insert(AuthReplay).values(**values).on_conflict_do_nothing(index_elements=["fingerprint"]))


async def ensure_character(session, account, platform, external_id, *, full_name: str = "Воин"):
    """Create a character only after verified login; negative keys are internal VK IDs."""
    from database.models import UserArmy, UserBase
    from core.config import settings
    validate_identity(platform, external_id)
    account = (await session.execute(select(PlayerAccount).where(
        PlayerAccount.id == account.id).with_for_update()
        .execution_options(populate_existing=True))).scalar_one()
    if account.legacy_telegram_id is not None:
        return account.legacy_telegram_id
    key = external_id if platform == "telegram" else -external_id
    player = await session.get(User, key)
    if player is None:
        player = User(telegram_id=key, full_name=full_name,
                      gold_coins=settings.STARTING_GOLD, diamonds=settings.STARTING_DIAMONDS,
                      army=UserArmy(infantry_count=10, archer_count=5, siege_count=0, barracks_level=1),
                      base=UserBase(hq_level=1, wall_level=1, wall_hp=500, max_wall_hp=500,
                                    defense_turret_level=1, defense_power=100, collector_level=1,
                                    last_collected_at=now_utc()))
        session.add(player)
        await session.flush()
    account.legacy_telegram_id = key
    await session.flush()
    return key
