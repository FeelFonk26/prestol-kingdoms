#!/usr/bin/env python3
"""Guarded additive world geography migration for the live TG/VK PRESTOL pilot.

Never deletes, merges, resets or reassigns gameplay rows. It creates only
world_kingdoms, world_provinces and world_memberships, then seeds ten
geographic points (all have NULL owners). No political rules are enabled.

Dry-run (no changes): python -m scripts.migrate_world_map --expected-world-id UUID
Apply: python -m scripts.migrate_world_map --expected-world-id UUID --apply

Requires a dedicated locally bound verified world and both pilot services
active. Apply stops both services, makes + verifies an offline PostgreSQL
backup, migrates inside one transaction, checks unchanged character/wallet
rows, and restarts the same services even if an error occurs.
"""
import argparse
import asyncio
import os
from pathlib import Path
from uuid import UUID

os.environ.setdefault("BOT_TOKEN", "offline-world-migration-does-not-send")
from sqlalchemy import inspect, select, func, text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from core.database import Base
from database.models import world  # noqa:F401
from database.models.platform_identity import SharedWorldBinding, PlayerAccount
from database.models.user import User
from database.models.world import WorldKingdom, WorldProvince, WorldMembership
from scripts.audit_shared_world import verify_both_connections
from scripts.bootstrap_fresh_world import FRESH_WORLD_NO_SNAPSHOT
from scripts.reset_pilot_world import (
    API_ENV, BOTS_ENV, BACKUP_DIR, PILOT_DIR,
    API_SERVICE, BOT_SERVICE, require_protected_env_files,
    ensure_service_topology, ensure_frozen, run_systemctl, service_active,
    make_backup,
)
from services.world_catalog import BETA_GEOGRAPHIC_HUBS
from services.deployment_checks import validate_world_schema

NEW_TABLES = frozenset({
    WorldProvince.__tablename__, WorldKingdom.__tablename__,
    WorldMembership.__tablename__,
})


def checked_world(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise argparse.ArgumentTypeError("Canonical expected world UUID required") from None
    return value


async def migrate(credential, expected, *, apply=False):
    """Call only after confirming the dedicated production DSN and world stamp."""
    engine = create_async_engine(credential["DATABASE_URL"], pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(731209, 2608)"))
            if (await conn.execute(text("SELECT current_schema()"))).scalar_one() != "public":
                raise RuntimeError("BLOCKED: unexpected database schema")
            stamp = (await conn.execute(
                select(SharedWorldBinding.world_id, SharedWorldBinding.source_snapshot_sha256)
                .where(SharedWorldBinding.key == "primary")
            )).one_or_none()
            if stamp is None or stamp.world_id != expected or stamp.source_snapshot_sha256 != FRESH_WORLD_NO_SNAPSHOT:
                raise RuntimeError("BLOCKED: expected fresh world identity absent")
            actual = await conn.run_sync(lambda db: set(inspect(db).get_table_names(schema="public")))
            complete = set(Base.metadata.tables)
            old = complete - NEW_TABLES
            if actual not in (old, complete):
                raise RuntimeError("BLOCKED: unknown/partial schema. No changes were made.")
            before_players = (await conn.execute(select(func.count()).select_from(User))).scalar_one()
            before_accounts = (await conn.execute(select(func.count()).select_from(PlayerAccount))).scalar_one()
            before_gold = (await conn.execute(select(func.coalesce(func.sum(User.gold_coins), 0)))).scalar_one()
            before_diamonds = (await conn.execute(select(func.coalesce(func.sum(User.diamonds), 0)))).scalar_one()
            if not apply:
                return {"mode": "up_to_date" if actual == complete else "pending",
                        "players": before_players, "accounts": before_accounts,
                        "hubs": len(BETA_GEOGRAPHIC_HUBS)}
            if actual == old:
                await conn.run_sync(lambda db: Base.metadata.create_all(
                    db, tables=[WorldKingdom.__table__, WorldProvince.__table__,
                                WorldMembership.__table__], checkfirst=False))
            count = (await conn.execute(select(func.count()).select_from(WorldProvince))).scalar_one()
            if count == 0:
                await conn.execute(WorldProvince.__table__.insert(), [{
                    "id": item.id, "name": item.name, "center_lat": item.lat,
                    "center_lon": item.lon, "owner_kingdom_id": None,
                    "ownership_revision": 0,
                } for item in BETA_GEOGRAPHIC_HUBS])
            else:
                provinces = (await conn.execute(
                    select(
                        WorldProvince.id, WorldProvince.name,
                        WorldProvince.center_lat, WorldProvince.center_lon,
                    ).order_by(WorldProvince.id)
                )).mappings().all()
                expected_provinces = {p.id: p for p in BETA_GEOGRAPHIC_HUBS}
                if len(provinces) != len(expected_provinces) or any(
                    p['id'] not in expected_provinces or
                    p['name'] != expected_provinces[p['id']].name or
                    abs(p['center_lat'] - expected_provinces[p['id']].lat) > 0.00001 or
                    abs(p['center_lon'] - expected_provinces[p['id']].lon) > 0.00001
                    for p in provinces
                ):
                    raise RuntimeError("BLOCKED: existing province catalog differs")
                # A subsequent run never resets existing ownership or memberships.
            after_players = (await conn.execute(select(func.count()).select_from(User))).scalar_one()
            after_accounts = (await conn.execute(select(func.count()).select_from(PlayerAccount))).scalar_one()
            after_gold = (await conn.execute(select(func.coalesce(func.sum(User.gold_coins), 0)))).scalar_one()
            after_diamonds = (await conn.execute(select(func.coalesce(func.sum(User.diamonds), 0)))).scalar_one()
            if (before_players, before_accounts, before_gold, before_diamonds) != (
                    after_players, after_accounts, after_gold, after_diamonds):
                raise RuntimeError("BLOCKED: player or wallet values changed; rollback")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        await validate_world_schema(sessions)
        return {"mode": "applied", "players": before_players,
                "accounts": before_accounts, "hubs": len(BETA_GEOGRAPHIC_HUBS)}
    finally:
        await engine.dispose()


async def run(expected, apply):
    if os.geteuid() != 0:
        raise RuntimeError("BLOCKED: root required to read protected pilot configuration")
    if Path(__file__).resolve().parents[1] != PILOT_DIR:
        raise RuntimeError("BLOCKED: migration must run from pilot checkout")
    bot, api = require_protected_env_files()
    if bot["EXPECTED_WORLD_ID"] != expected or api["EXPECTED_WORLD_ID"] != expected:
        raise RuntimeError("BLOCKED: world UUID not equal to both service configurations")
    verified = await verify_both_connections(bot, api)
    if verified != expected:
        raise RuntimeError("BLOCKED: physical PostgreSQL world mismatch")
    if not apply:
        result = await migrate(api, expected)
        print("WORLD MAP MIGRATION DRY RUN:", result["mode"])
        print("Existing player rows:", result["players"])
        print("Canonical player accounts:", result["accounts"])
        print("Geographical hubs to verify:", result["hubs"])
        print("Nothing was changed.")
        return
    ensure_service_topology()
    print("Validated same TG/VK world. Stopping only the two pilot services.")
    try:
        run_systemctl("stop", BOT_SERVICE, API_SERVICE)
        ensure_frozen()
        backup = make_backup(api, BACKUP_DIR, expected)
        print("Verified pre-migration PostgreSQL backup:", backup)
        result = await migrate(api, expected, apply=True)
        print("WORLD MAP MIGRATION:", result["mode"])
        print("Existing player rows preserved:", result["players"])
        print("Canonical player accounts preserved:", result["accounts"])
        print("World province markers:", result["hubs"])
    finally:
        run_systemctl("start", API_SERVICE, BOT_SERVICE)
        if not (service_active(API_SERVICE) and service_active(BOT_SERVICE)):
            raise RuntimeError("BLOCKED: pilot services did not restart")
    print("World binding, accounts, wallet values and services preserved.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-world-id", type=checked_world, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.expected_world_id, args.apply))


if __name__ == "__main__":
    main()
