#!/usr/bin/env python3
"""Verify every migrated record, then stamp a NEW PostgreSQL world for cutover.

This is NOT a live deployment command. Stamping adds exactly one metadata row
to a new, isolated and unserved database, and never points Telegram/VK at it.
A human-controlled maintenance cutover must stop all legacy writers first.
No secrets, player IDs, balances or signed tokens are printed.
"""
import argparse
import asyncio
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

os.environ.setdefault("BOT_TOKEN", "offline-world-stamp")
from database.models.platform_identity import SharedWorldBinding
from scripts.verify_postgres_copy import verify_copy


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def stamp_verified_world(snapshot: Path, target_url: str) -> str:
    """Only stamp a byte-for-byte verified SQLite import with no prior world."""
    if not target_url.startswith("postgresql+asyncpg://"):
        raise ValueError("World must be an isolated PostgreSQL+asyncpg database")
    # Verify before writing anything, including wallet, army and archived receipts.
    await verify_copy(snapshot, target_url)
    source_digest = file_sha256(snapshot)
    engine = create_async_engine(target_url, pool_pre_ping=True)
    try:
        async with engine.begin() as con:
            bound = (await con.execute(select(SharedWorldBinding))).scalars().all()
            if bound:
                raise ValueError("World already stamped: refusing to change its identity")
            world_id = str(uuid4())
            await con.execute(SharedWorldBinding.__table__.insert().values(
                key="primary", world_id=world_id,
                source_snapshot_sha256=source_digest,
                stamped_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ))
        return world_id
    finally:
        await engine.dispose()


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True,
                     help="Frozen post-maintenance SQLite backup, never the live file")
    cli.add_argument("--stamp", action="store_true",
                     help="Add the single world binding after read-only full verification")
    args = cli.parse_args()
    url = os.environ.get("CUTOVER_DATABASE_URL", "")
    if not url:
        raise SystemExit("CUTOVER_DATABASE_URL must be provided through protected environment")
    if args.stamp:
        world = asyncio.run(stamp_verified_world(args.source, url))
        print("VERIFIED WORLD STAMPED:", world)
        print("Set EXPECTED_WORLD_ID to this exact UUID in BOTH production services.")
        print("No gameplay service or endpoint was switched.")
    else:
        report = asyncio.run(verify_copy(args.source, url))
        print("READ ONLY VERIFIED:", len(report), "legacy table(s).")
        print("Use --stamp only after the isolated destination and backup are approved.")


if __name__ == "__main__":
    main()
