#!/usr/bin/env python3
"""Guarded test-world reset for PRESTOL's shared Telegram/VK pilot.

Removes ALL gameplay and account rows while retaining the PostgreSQL schema,
a verified shared-world binding, and protected bot credentials. The pilot API
and bot services are stopped for a consistent full backup and the deletion.
No other systemd services or databases are touched.

Dry-run (default):
  python -m scripts.reset_pilot_world --expected-world-id UUID

Apply (root, explicit owner authorization):
  python -m scripts.reset_pilot_world --expected-world-id UUID --apply

The operation refuses a mismatched world, unexpected schema, concurrent DB
connections, nonlocal PostgreSQL, or missing/invalid backup. On any failure
after stopping services, the finally block attempts to restart both.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

# ORM imports require a token even though no Telegram request will be sent.
os.environ.setdefault("BOT_TOKEN", "offline-pilot-reset-no-telegram-calls")
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from core.database import Base
from database.models import army, base, battle, group, market, platform_identity, user  # noqa:F401
from scripts.audit_shared_world import (
    audit_pair, read_environment, verify_both_connections,
)
from scripts.bootstrap_fresh_world import FRESH_WORLD_NO_SNAPSHOT

API_ENV = Path("/etc/prestol-platform-api.env")
BOTS_ENV = Path("/etc/prestol-platform-bots.env")
BACKUP_DIR = Path("/root/prestol-backups")
PILOT_DIR = Path("/opt/prestol-platform-pilot")
API_SERVICE = "prestol-platform-api.service"
BOT_SERVICE = "prestol-platform-bots.service"
OLD_WRITERS = ("prestol.service", "prestol-api.service")
BINDING = "platform_world_binding"


def expected_tables():
    """Only known, reviewed gameplay tables may ever be truncated."""
    return frozenset(Base.metadata.tables) - {BINDING}


def validate_expected_world(value: str) -> str:
    try:
        if str(UUID(value)) != value:
            raise ValueError("Noncanonical world ID")
    except (ValueError, TypeError, AttributeError):
        raise ValueError("A canonical --expected-world-id is required") from None
    return value


def validate_database_target(url: str) -> None:
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("BLOCKED: shared PostgreSQL required")
    parsed = make_url(url)
    if (parsed.host not in ("127.0.0.1", "localhost", "::1") or
            not parsed.database or parsed.database in
            ("postgres", "template0", "template1")):
        raise RuntimeError("BLOCKED: only the dedicated local PRESTOL database may be reset")


def require_protected_env_files() -> tuple[dict, dict]:
    for path in (API_ENV, BOTS_ENV):
        if not path.is_file() or path.is_symlink():
            raise RuntimeError("BLOCKED: protected pilot service environment missing")
    bot = read_environment(BOTS_ENV)
    api = read_environment(API_ENV)
    audit_pair(bot, api)
    validate_database_target(api["DATABASE_URL"])
    return bot, api


def service_active(unit: str) -> bool:
    return subprocess.run(
        ("systemctl", "is-active", "--quiet", unit),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0


def run_systemctl(action: str, *units: str) -> None:
    subprocess.run(
        ("systemctl", action, *units), check=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def ensure_service_topology() -> None:
    if any(service_active(unit) for unit in OLD_WRITERS):
        raise RuntimeError("BLOCKED: old PRESTOL writers must be inactive")
    if not (service_active(API_SERVICE) and service_active(BOT_SERVICE)):
        raise RuntimeError("BLOCKED: both pilot services must be active before maintenance")


def ensure_frozen() -> None:
    if service_active(API_SERVICE) or service_active(BOT_SERVICE):
        raise RuntimeError("BLOCKED: shared-world services must be stopped before reset")


async def verify_reset_target(connection, expected_world_id: str) -> dict[str, int]:
    """Strictly audit exact public schema, stamp, and absence of other DB users."""
    if connection.dialect.name != "postgresql":
        raise RuntimeError("BLOCKED: only PostgreSQL reset is supported")
    schema = (await connection.execute(text("SELECT current_schema()"))).scalar_one()
    if schema != "public":
        raise RuntimeError("BLOCKED: expected the public schema")
    current_db = (await connection.execute(text("SELECT current_database()"))).scalar_one()
    if current_db in ("postgres", "template0", "template1"):
        raise RuntimeError("BLOCKED: refusing a PostgreSQL maintenance database")

    actual = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names(schema="public")))
    wanted = set(Base.metadata.tables)
    if actual != wanted or BINDING not in wanted:
        raise RuntimeError("BLOCKED: database tables differ from the audited PRESTOL schema")

    row = (await connection.execute(text(
        'SELECT world_id, source_snapshot_sha256 FROM public.platform_world_binding WHERE key = :key'
    ), {"key": "primary"})).one_or_none()
    count = (await connection.execute(text(
        "SELECT COUNT(*) FROM public.platform_world_binding"
    ))).scalar_one()
    if count != 1 or not row or row[0] != expected_world_id or row[1] != FRESH_WORLD_NO_SNAPSHOT:
        raise RuntimeError("BLOCKED: wrong world or non-fresh world provenance")

    users = (await connection.execute(text(
        "SELECT COUNT(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND pid <> pg_backend_pid() "
        "AND backend_type = 'client backend'"
    ))).scalar_one()
    if users:
        raise RuntimeError("BLOCKED: concurrent PostgreSQL connections remain; no reset performed")

    counts = {}
    for table in sorted(expected_tables()):
        # All identifiers derive solely from reviewed ORM metadata.
        counts[table] = (await connection.execute(text(
            f'SELECT COUNT(*) FROM public."{table}"'
        ))).scalar_one()
    return counts


async def inspect_world(api: dict, expected_world_id: str, *, apply: bool = False,
                        expected_counts: dict[str, int] | None = None):
    engine = create_async_engine(api["DATABASE_URL"], pool_pre_ping=True, pool_size=1, max_overflow=0)
    try:
        async with engine.begin() as connection:
            if apply:
                await connection.execute(text("SELECT pg_advisory_xact_lock(731209, 2606)"))
            counts = await verify_reset_target(connection, expected_world_id)
            if apply and expected_counts is not None and counts != expected_counts:
                raise RuntimeError("BLOCKED: row counts changed since the verified backup")
            if apply:
                tables = ", ".join(f'public."{name}"' for name in sorted(expected_tables()))
                # No CASCADE: unknown FK dependents must cause a failure and
                # transaction rollback instead of deleting unrelated records.
                await connection.execute(text("TRUNCATE TABLE " + tables +
                                              " RESTART IDENTITY RESTRICT"))
                for table in sorted(expected_tables()):
                    remaining = (await connection.execute(text(
                        f'SELECT COUNT(*) FROM public."{table}"'
                    ))).scalar_one()
                    if remaining:
                        raise RuntimeError("BLOCKED: nonempty table after reset: " + table)
                stamp = (await connection.execute(text(
                    "SELECT world_id FROM public.platform_world_binding WHERE key='primary'"
                ))).scalar_one()
                if stamp != expected_world_id:
                    raise RuntimeError("BLOCKED: world stamp changed during reset")
            return counts
    finally:
        await engine.dispose()


def make_backup(api: dict, backup_dir: Path, expected_world_id: str) -> Path:
    if backup_dir.is_symlink() or (backup_dir.exists() and not backup_dir.is_dir()):
        raise RuntimeError("BLOCKED: invalid backup directory")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup_dir.chmod(0o700)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    path = backup_dir / f"prestol-before-reset-{expected_world_id[:8]}-{timestamp}.dump"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    parsed = make_url(api["DATABASE_URL"])
    env = os.environ.copy()
    env["PGPASSWORD"] = parsed.password or ""
    cmd = (
        "pg_dump", "--format=custom", "--no-password", "--no-owner",
        "--host", parsed.host, "--port", str(parsed.port or 5432),
        "--username", parsed.username, "--dbname", parsed.database,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            result = subprocess.run(cmd, stdout=stream, stderr=subprocess.DEVNULL,
                                    env=env, check=False)
            stream.flush()
            os.fsync(stream.fileno())
        if result.returncode or path.stat().st_size < 100:
            raise RuntimeError("BLOCKED: pg_dump backup failed")
        if subprocess.run(("pg_restore", "--list", str(path)),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          check=False).returncode:
            raise RuntimeError("BLOCKED: backup archive verification failed")
        return path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


async def main_async(expected: str, apply: bool):
    if os.geteuid() != 0:
        raise RuntimeError("BLOCKED: run as root; protected credentials must stay local")
    if PILOT_DIR != Path(__file__).resolve().parents[1]:
        raise RuntimeError("BLOCKED: wrong deployment checkout; use the pilot directory")
    bot, api = require_protected_env_files()
    validate_expected_world(expected)
    if bot["EXPECTED_WORLD_ID"] != expected or api["EXPECTED_WORLD_ID"] != expected:
        raise RuntimeError("BLOCKED: world ID differs from protected service settings")

    # Verify both independent credentials, not just a plausible URL.
    verified_world = await verify_both_connections(bot, api)
    if verified_world != expected:
        raise RuntimeError("BLOCKED: physical world mismatch")

    if not apply:
        # A nonfrozen dry run cannot use the exclusive-connection audit while
        # services are active. Show counts from a read-only connection.
        engine = create_async_engine(api["DATABASE_URL"], pool_pre_ping=True)
        try:
            async with engine.connect() as connection:
                schema = (await connection.execute(text("SELECT current_schema()"))).scalar_one()
                rows = (await connection.execute(text(
                    "SELECT world_id, source_snapshot_sha256 FROM public.platform_world_binding WHERE key='primary'"
                ))).one_or_none()
                actual = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names(schema="public")))
                if (schema != "public" or not rows or rows[0] != expected or
                        rows[1] != FRESH_WORLD_NO_SNAPSHOT or
                        actual != set(Base.metadata.tables)):
                    raise RuntimeError("BLOCKED: dry-run world/schema mismatch")
                print("DRY RUN: confirmed dedicated shared world and reviewed schema")
                for name in sorted(expected_tables()):
                    count = (await connection.execute(text(
                        f'SELECT COUNT(*) FROM public."{name}"'
                    ))).scalar_one()
                    print(f"{name}: {count}")
        finally:
            await engine.dispose()
        print("No changes were made. To reset, rerun with --apply.")
        return

    ensure_service_topology()
    print("Validated single PRESTOL world. Temporarily stopping the pilot API and bots.")
    try:
        run_systemctl("stop", BOT_SERVICE, API_SERVICE)
        ensure_frozen()
        # The backup is made only while all known application writers are stopped.
        # New connections from unexpected services are rejected before deletion.
        counts = await inspect_world(api, expected)
        backup_path = make_backup(api, BACKUP_DIR, expected)
        print("Verified PostgreSQL backup:", backup_path)
        deleted = await inspect_world(api, expected, apply=True,
                                      expected_counts=counts)
        remaining = await inspect_world(api, expected)
        if any(remaining.values()):
            raise RuntimeError("BLOCKED: reset verification failed")
        print("RESET COMPLETE: all", sum(deleted.values()),
              "player/gameplay/session/link rows cleared across", len(deleted), "tables")
        print("World ID and PostgreSQL schema preserved:", expected)
    finally:
        # Always attempt to bring back the same pilot services, even when
        # backup or validation fails. A failed reset transaction rolls back.
        run_systemctl("start", API_SERVICE, BOT_SERVICE)
        if not (service_active(API_SERVICE) and service_active(BOT_SERVICE)):
            raise RuntimeError("BLOCKED: pilot services did not restart")
    print("Pilot services restarted. TG and VK can now register fresh characters.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-world-id", required=True, type=validate_expected_world)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(main_async(args.expected_world_id, args.apply))


if __name__ == "__main__":
    main()
