#!/usr/bin/env python3
"""Read-only SQLite inspection and *staging-only* PostgreSQL copy.

Source stays untouched, even during --copy. Always use a new dedicated
PostgreSQL database, never a production database. Do not use this command
to switch an existing Telegram bot from SQLite to PostgreSQL.
"""
import argparse
import asyncio
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import Boolean, DateTime, func, inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine

os.environ.setdefault("BOT_TOKEN", "migration-tool-does-not-contact-telegram")
from core.database import Base
from database.models import army, base, battle, group, market, platform_identity, user  # noqa: F401

IGNORED_TABLES = {"alembic_version"}


def connect_readonly(path: Path):
    if not path.is_file():
        raise ValueError(f"SQLite source does not exist: {path}")
    # mode=ro never writes a WAL or creates an absent database.
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def inspect_source(path: Path):
    with connect_readonly(path) as db:
        bad = db.execute("PRAGMA quick_check").fetchone()[0]
        if bad != "ok":
            raise ValueError("Source SQLite quick_check failed; DO NOT MIGRATE")
        present = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()}
        known = set(Base.metadata.tables)
        unknown = present - known - IGNORED_TABLES
        if unknown:
            raise ValueError("Unknown source tables (refusing incomplete copy): " + ", ".join(sorted(unknown)))
        report = {}
        for table in Base.metadata.sorted_tables:
            if table.name not in present:
                continue
            quoted = '"' + table.name.replace('"', '""') + '"'
            source_cols = {row["name"] for row in db.execute(f"PRAGMA table_info({quoted})")}
            extra = source_cols - {column.name for column in table.columns}
            if extra:
                raise ValueError(f"Unknown columns in {table.name}: {sorted(extra)}")
            count = db.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
            report[table.name] = count
        if "users" not in present:
            raise ValueError("No users table found; incorrect source database?")
        for name in ("user_armies", "user_bases"):
            if name in present:
                orphan_query = (
                    f"SELECT COUNT(*) FROM {name} AS child "
                    "LEFT JOIN users AS parent ON child.user_id=parent.telegram_id "
                    "WHERE parent.telegram_id IS NULL"
                )
                if db.execute(orphan_query).fetchone()[0]:
                    raise ValueError(f"Broken foreign keys in source: {name}")
        return report


def serialize_row(table, row):
    values = {}
    for column in table.columns:
        if column.name not in row.keys():
            continue
        value = row[column.name]
        if value is not None and isinstance(column.type, Boolean):
            value = bool(value)
        if value is not None and isinstance(column.type, DateTime) and isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if value.tzinfo is not None:
                # Model DateTime columns intentionally use naive UTC.
                from datetime import timezone
                value = value.astimezone(timezone.utc).replace(tzinfo=None)
        values[column.name] = value
    return values


async def copy_snapshot(source, url, expected):
    if not url.startswith("postgresql+asyncpg://"):
        raise ValueError("Target must be a PostgreSQL+asyncpg database")
    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        # Everything, including schema construction, uses ONE transaction.
        # A failure leaves no migrated rows in the destination.
        async with engine.begin() as conn:
            existing = await conn.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            unknown_destination = existing - set(Base.metadata.tables) - IGNORED_TABLES
            if unknown_destination:
                raise ValueError("Destination has unknown tables. Use an EMPTY dedicated staging DB.")
            for name in existing & set(Base.metadata.tables):
                count = (await conn.execute(
                    select(func.count()).select_from(Base.metadata.tables[name])
                )).scalar_one()
                if count:
                    raise ValueError("Destination has existing rows: " + name)
            await conn.run_sync(Base.metadata.create_all)
            with connect_readonly(source) as sqlite:
                for table in Base.metadata.sorted_tables:
                    if table.name not in expected:
                        continue
                    quoted = '"' + table.name.replace('"', '""') + '"'
                    cursor = sqlite.execute(f"SELECT * FROM {quoted}")
                    copied = 0
                    while True:
                        page = cursor.fetchmany(250)
                        if not page:
                            break
                        batch = [serialize_row(table, row) for row in page]
                        await conn.execute(table.insert(), batch)
                        copied += len(batch)
                    if copied != expected[table.name]:
                        raise ValueError(f"Source changed while copying {table.name}; aborting")
                    actual = (await conn.execute(
                        select(func.count()).select_from(table)
                    )).scalar_one()
                    if actual != copied:
                        raise ValueError(f"Destination count mismatch: {table.name}")
            # Explicitly set generated serial sequences beyond migrated IDs.
            for name in ("market_items", "battle_logs"):
                if expected.get(name, 0):
                    await conn.execute(text(
                        "SELECT setval(pg_get_serial_sequence(:table, 'id'), "
                        "(SELECT MAX(id) FROM " + name + "), true)"
                    ), {"table": name})
        return expected
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Path to a SQLite snapshot, not production's live file")
    parser.add_argument("--copy", action="store_true", help="Copy to a brand-new staging PostgreSQL DB")
    args = parser.parse_args()
    report = inspect_source(args.source)
    print("Validated SQLite snapshot. Counts:", ", ".join(f"{k}={v}" for k, v in report.items()))
    if args.copy:
        url = os.environ.get("PILOT_DATABASE_URL", "")
        if not url:
            raise SystemExit("PILOT_DATABASE_URL env is required for --copy; never print credentials")
        asyncio.run(copy_snapshot(args.source, url, report))
        print("Staging copy validated and committed. Source SQLite was not modified.")
    else:
        print("Dry run ONLY. No PostgreSQL copy or live game changes performed.")


if __name__ == "__main__":
    main()
