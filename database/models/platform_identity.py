"""Additive platform identity schema; existing gameplay keys remain unchanged."""
from datetime import datetime
from sqlalchemy import BigInteger, String, DateTime, ForeignKey, UniqueConstraint, Integer
from sqlalchemy.orm import Mapped, mapped_column
from core.database import Base


class PlayerAccount(Base):
    __tablename__ = "player_accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    legacy_telegram_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.telegram_id"), unique=True, nullable=True
    )


class PlatformIdentity(Base):
    __tablename__ = "platform_identities"
    __table_args__ = (UniqueConstraint("account_id", "platform"),)
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    external_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        ForeignKey("player_accounts.id"), nullable=False, index=True
    )


class LinkChallenge(Base):
    __tablename__ = "platform_link_challenges"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("player_accounts.id"), nullable=False)
    target_platform: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuthReplay(Base):
    __tablename__ = "platform_auth_replays"
    fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class GameSession(Base):
    __tablename__ = "game_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("player_accounts.id"), nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class GameplayReceipt(Base):
    __tablename__ = "gameplay_receipts"
    account_id: Mapped[str] = mapped_column(ForeignKey("player_accounts.id"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[str] = mapped_column(String(8192), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)


class SharedWorldBinding(Base):
    """Per-database cutover stamp; both production bot and API must verify it.

    This random stamp is written only after a complete verified SQLite import,
    never by create_all(), bot login, or normal application startup.
    """
    __tablename__ = "platform_world_binding"

    key: Mapped[str] = mapped_column(String(16), primary_key=True)
    world_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    source_snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    stamped_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class RegistrationDraft(Base):
    """Short-lived confirmation for an explicit name choice on either platform.

    An unconfirmed draft never creates a PlayerAccount, PlatformIdentity,
    User, bonus, army, or base. The reference is random and cannot authorize
    a different identity: the server independently verifies the sender.
    """
    __tablename__ = "platform_registration_drafts"

    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    external_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference: Mapped[str] = mapped_column(String(24), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class ChatLinkPending(Base):
    """Confirmation awaiting the target's explicit approval in a private bot chat.

    Only a hashed challenge is stored. Never persist plaintext invite tokens,
    which may appear in Telegram deep links or as private VK messages.
    """
    __tablename__ = "chat_link_pending"

    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    external_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    token_hash: Mapped[str] = mapped_column(
        ForeignKey("platform_link_challenges.token_hash"), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class FortuneWheelState(Base):
    """One free spin per 24 hours per shared character, not per platform."""
    __tablename__ = "fortune_wheel_state"
    account_id: Mapped[str] = mapped_column(ForeignKey("player_accounts.id", ondelete="CASCADE"), primary_key=True)
    last_free_spin_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DailyStreakState(Base):
    """Next reward day (1..7) for the linked TG/VK character."""
    __tablename__ = "daily_streak_state"
    account_id: Mapped[str] = mapped_column(ForeignKey("player_accounts.id", ondelete="CASCADE"), primary_key=True)
    next_day: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
