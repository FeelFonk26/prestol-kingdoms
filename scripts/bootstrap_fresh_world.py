#!/usr/bin/env python3
"""Initialize a NEW empty PostgreSQL game world, without importing SQLite.

This is deliberately different from prepare_verified_cutover: it discards
all old gameplay history by starting a separate database. It does NOT alter
existing databases, services, credentials, Nginx, or bot tokens.

Only use with an explicitly created, dedicated, EMPTY PostgreSQL database.
"""
import argparse
import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ.setdefault("BOT_TOKEN", "offline-fresh-world-setup")
from core.database import Base
from database.models import army, base, battle, group, market, platform_identity, user  # noqa: F401
from database.models.platform_identity import SharedWorldBinding
from services.deployment_checks import validate_world_connection, validate_world_schema

# An unambiguous non-SHA sentinel: NO legacy SQLite snapshot was imported.
# The column is non-null for compatibility with older deployed schema.
FRESH_WORLD_NO_SNAPSHOT = "0" * 64


async def bootstrap_fresh_world(target_url: str) -> str:
    """Atomically create tables and one unique world stamp in a blank database.

    Refuses an already used or partially populated database, even when it has
    zero players. PostgreSQL DDL and the stamp share one transaction.
    """
    if not target_url.startswith("postgresql+asyncpg://"):
        raise ValueError("A dedicated PostgreSQL+asyncpg URL is required")
    parsed = make_url(target_url)
    if not parsed.host or not parsed.database or parsed.database in (
        "postgres", "template0", "template1"
    ):
        raise ValueError("Refusing a default or unspecified PostgreSQL database")

    engine = create_async_engine(target_url, pool_pre_ping=True)
    try:
        async with engine.begin() as connection:
            # Serialise concurrent bootstrap attempts on the same database.
            await connection.execute(text("SELECT pg_advisory_xact_lock(731209, 2604)"))
            schema = (await connection.execute(text("SELECT current_schema()"))).scalar_one()
            if schema != "public":
                raise RuntimeError("Fresh-world bootstrap requires the default public schema")
            # Include tables, views, materialized views, sequences and foreign tables.
            # Any existing user object means this is NOT a fresh game database.
            existing = (await connection.execute(text("""
                SELECT c.relname
                  FROM pg_catalog.pg_class AS c
                  JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                 WHERE n.nspname NOT LIKE 'pg\\_%' ESCAPE '\\'
                   AND n.nspname <> 'information_schema'
                   AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
                 LIMIT 1
            """))).scalar_one_or_none()
            if existing is not None:
                raise RuntimeError(
                    "BLOCKED: PostgreSQL contains existing objects; "
                    "create a separate EMPTY database. No data was modified."
                )

            await connection.run_sync(Base.metadata.create_all)
            world_id = str(uuid4())
            await connection.execute(SharedWorldBinding.__table__.insert().values(
                key="primary",
                world_id=world_id,
                source_snapshot_sha256=FRESH_WORLD_NO_SNAPSHOT,
                stamped_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ))
        # Read back via a different connection before reporting a valid world.
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        await validate_world_connection(sessions, world_id)
        await validate_world_schema(sessions)
        return world_id
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true",
                        help="Actually create the fresh schema and world stamp")
    parser.add_argument("--confirm-no-legacy-data", action="store_true",
                        help="Confirm that old characters, receipts and game history are NOT to be imported")
    args = parser.parse_args()
    if not args.initialize or not args.confirm_no_legacy_data:
        parser.error("Both --initialize and --confirm-no-legacy-data are required")
    target_url = os.environ.get("FRESH_DATABASE_URL", "")
    if not target_url:
        parser.error("Set FRESH_DATABASE_URL in the protected server environment")
    world_id = asyncio.run(bootstrap_fresh_world(target_url))
    print("FRESH POSTGRESQL WORLD: PASS")
    print("EXPECTED_WORLD_ID:", world_id)
    print("Players, wallets and legacy receipts imported: 0")
    print("NO services, DNS, Nginx or Telegram/VK settings were switched.")


if __name__ == "__main__":
    main()
