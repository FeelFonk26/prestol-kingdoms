"""Server-authoritative world geography and future territorial ownership.

Territory/realm rights are NOT inferred from client map graphics. No automatic
country join or conquest exists in this release: all seeded provinces are
unassigned until server-side political rules have been approved.
"""
from datetime import datetime
from sqlalchemy import (
    DateTime, Float, ForeignKey, Integer, String, UniqueConstraint,
    CheckConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from core.database import Base


class WorldKingdom(Base):
    __tablename__ = "world_kingdoms"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(96), nullable=False, unique=True)
    capital_province_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class WorldProvince(Base):
    __tablename__ = "world_provinces"
    __table_args__ = (
        CheckConstraint("center_lat >= -90 AND center_lat <= 90", name="province_lat"),
        CheckConstraint("center_lon >= -180 AND center_lon <= 180", name="province_lon"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(96), nullable=False, unique=True)
    center_lat: Mapped[float] = mapped_column(Float, nullable=False)
    center_lon: Mapped[float] = mapped_column(Float, nullable=False)
    # This is deliberately NULL for the geographic beta map. Absence of an
    # owner is NOT a historically verified political status.
    owner_kingdom_id: Mapped[str | None] = mapped_column(
        ForeignKey("world_kingdoms.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    ownership_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)


class WorldMembership(Base):
    """One kingdom affiliation per canonical player, never per Telegram/VK ID.

    No self-service joining exists until politics/eligibility are implemented.
    """
    __tablename__ = "world_memberships"
    account_id: Mapped[str] = mapped_column(
        ForeignKey("player_accounts.id", ondelete="CASCADE"), primary_key=True
    )
    kingdom_id: Mapped[str] = mapped_column(
        ForeignKey("world_kingdoms.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
