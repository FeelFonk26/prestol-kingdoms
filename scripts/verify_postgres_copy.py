#!/usr/bin/env python3
"""Read-only, exact row comparison of a frozen SQLite backup and PostgreSQL.

A row count can pass even if 9999 gold became 99. This verifier compares every
legacy column of every game table by PRIMARY KEY after normalising SQLite's
datetime/bool encoding. Also compares the full historical API-sidecar archive.

No CREATE/INSERT/UPDATE/DELETE statements, no database credentials in output.
Only use a CONSISTENT, FROZEN backup created AFTER all legacy writers stopped.
"""
import argparse
import asyncio
import hashlib
import os
import sqlite3
from pathlib import Path

from sqlalchemy import Boolean, DateTime, inspect, select, func
from sqlalchemy.ext.asyncio import create_async_engine

os.environ.setdefault("BOT_TOKEN", "offline-verify-only")
from core.database import Base
from database.models import army, base, battle, group, market, platform_identity, user  # noqa: F401
from scripts.sqlite_to_postgres_pilot import (
    ARCHIVE_ONLY_TABLES, IGNORED_TABLES, archive_table,
    _legacy_archive, connect_readonly, inspect_source, serialize_row,
)


def comparable(value, column):
    if value is None:
        return None
    if isinstance(column.type, Boolean):
        return bool(value)
    if isinstance(column.type, DateTime):
        # Python datetime can be round-tripped through both drivers.
        return value.isoformat(timespec="microseconds")
    if isinstance(value, memoryview):
        return bytes(value)
    return value


def value_fingerprint(table, cols, values):
    """Never log player data or source row values, even on mismatch."""
    payload = repr(tuple(comparable(v, table.c[col]) for col, v in zip(cols, values)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def verify_copy(source: Path, url: str) -> dict[str, int]:
    if not isinstance(url, str) or not url.startswith("postgresql+asyncpg://"):
        raise ValueError("Only a PostgreSQL+asyncpg target can be verified")
    expected = inspect_source(source)
    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with engine.connect() as pg:
            present = await pg.run_sync(lambda con: set(inspect(con).get_table_names()))
            for name in expected:
                if name not in ARCHIVE_ONLY_TABLES and name not in present:
                    raise ValueError("Destination table missing: " + name)
            if ARCHIVE_ONLY_TABLES.intersection(expected) and archive_table.name not in present:
                raise ValueError("Legacy archive table missing")
            unknown = present - set(Base.metadata.tables) - IGNORED_TABLES - {archive_table.name}
            if unknown:
                raise ValueError("Unrecognised PostgreSQL tables: " + ", ".join(sorted(unknown)))
            with connect_readonly(source) as sqlite:
                for table in Base.metadata.sorted_tables:
                    name = table.name
                    if name == "platform_world_binding":
                        # The source may already have an EMPTY ORM-created world
                        # table (test/staging), or no such table (actual old SQLite).
                        # Exactly one new verified stamp is permitted afterwards.
                        if expected.get(name, 0):
                            raise ValueError("Legacy SQLite must not contain a world stamp")
                        if name in present:
                            stamps = (await pg.execute(select(
                                table.c.key, table.c.source_snapshot_sha256
                            ))).all()
                            if stamps:
                                digest = hashlib.sha256()
                                with open(source, "rb") as frozen:
                                    for chunk in iter(lambda: frozen.read(1024 * 1024), b""):
                                        digest.update(chunk)
                                if (len(stamps) != 1 or stamps[0].key != "primary"
                                        or stamps[0].source_snapshot_sha256 != digest.hexdigest()):
                                    raise ValueError("World binding does not match this source snapshot")
                        continue
                    if name not in expected:
                        if name in present:
                            actual = (await pg.execute(
                                select(func.count()).select_from(table)
                            )).scalar_one()
                            if actual:
                                raise ValueError("Extra destination records in " + name)
                        continue
                    quoted = '"' + name.replace('"', '""') + '"'
                    columns = [col["name"] for col in sqlite.execute(
                        f"PRAGMA table_info({quoted})")]
                    order = [col.name for col in table.primary_key.columns]
                    if not order:
                        raise ValueError("Table has no primary key: " + name)
                    # Column names were checked against ORM by inspect_source.
                    # Never use user-controlled table or column names.
                    sqlite_order = ", ".join('"' + key + '"' for key in order)
                    rows = sqlite.execute(
                        f"SELECT * FROM {quoted} ORDER BY {sqlite_order}"
                    )
                    pg_query = select(*(table.c[col] for col in columns)).order_by(
                        *(table.c[key] for key in order)
                    )
                    compared = 0
                    async with pg.stream(pg_query) as stream:
                        while True:
                            old = rows.fetchone()
                            current = await stream.fetchone()
                            if old is None and current is None:
                                break
                            if old is None or current is None:
                                raise ValueError("Record count mismatch in " + name)
                            source_values = serialize_row(table, old)
                            if value_fingerprint(table, columns, [
                                source_values[col] for col in columns
                            ]) != value_fingerprint(table, columns, current):
                                raise ValueError("Data mismatch in " + name + " row " + str(compared + 1))
                            compared += 1
                    if compared != expected[name]:
                        raise ValueError("Record count changed in " + name)
                if archive_table.name in present:
                    for name in ARCHIVE_ONLY_TABLES.intersection(expected):
                        archive = _legacy_archive(sqlite, name)
                        stored = (await pg.execute(
                            select(archive_table).where(archive_table.c.table_name == name)
                        )).mappings().one_or_none()
                        if stored is None or any(stored[key] != value
                                                 for key, value in archive.items()):
                            raise ValueError("Archived legacy API data differs")
            # Refuse a populated archive if the SQLite source had none.
            if archive_table.name in present:
                archive_count = (await pg.execute(
                    select(func.count()).select_from(archive_table)
                )).scalar_one()
                if archive_count != len(ARCHIVE_ONLY_TABLES.intersection(expected)):
                    raise ValueError("Destination contains unverified archive rows")
            return expected
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True,
                        help="A frozen verified SQLite snapshot, NEVER the live DB")
    args = parser.parse_args()
    url = os.environ.get("VERIFY_DATABASE_URL", "")
    if not url:
        raise SystemExit("VERIFY_DATABASE_URL is required; credentials must stay in protected environment")
    report = asyncio.run(verify_copy(args.source, url))
    print("EXACT MATCH: all legacy game rows/columns and API archive verified.")
    print("Counts:", ", ".join(f"{name}={count}" for name, count in sorted(report.items())))
    print("Read only: no database changes performed.")


if __name__ == "__main__":
    main()
