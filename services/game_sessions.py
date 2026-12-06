"""Opaque, revocable sessions. Caller owns the database transaction."""
import secrets
from datetime import timedelta
from sqlalchemy.ext.asyncio import AsyncSession
from database.models.platform_identity import GameSession, PlatformIdentity
from services.platform_accounts import digest, now_utc, validate_identity


async def issue_session(session: AsyncSession, platform: str, external_id: int) -> str:
    """Only call after successful authentication of the external identity."""
    validate_identity(platform, external_id)
    identity = await session.get(PlatformIdentity, (platform, external_id))
    if identity is None:
        raise ValueError("Unknown identity")
    token = secrets.token_urlsafe(32)
    session.add(GameSession(token_hash=digest(token), account_id=identity.account_id,
                            platform=platform, expires_at=now_utc()+timedelta(hours=12)))
    await session.flush()
    return token


async def authenticate_session(session: AsyncSession, token: str) -> GameSession:
    if not isinstance(token, str) or len(token) != 43:
        raise ValueError("Invalid session")
    record = await session.get(GameSession, digest(token))
    if record is None or record.revoked_at is not None or record.expires_at <= now_utc():
        raise ValueError("Invalid session")
    return record


async def revoke_session(session: AsyncSession, token: str) -> None:
    record = await authenticate_session(session, token)
    record.revoked_at = now_utc()
    await session.flush()
