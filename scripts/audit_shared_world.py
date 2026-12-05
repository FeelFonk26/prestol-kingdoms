#!/usr/bin/env python3
"""Read-only preflight: bot and API must use EXACTLY ONE physical PostgreSQL.

Checks the two protected environment files without printing tokens/passwords,
compares the canonical PG host/port/database and independently reads the world
stamp through both credentials. It never edits services, Nginx or game data.
"""
import argparse
import asyncio
import os
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

os.environ.setdefault("BOT_TOKEN", "offline-db-audit-only")
from database.models.platform_identity import SharedWorldBinding


def read_environment(path: Path) -> dict[str, str]:
    if not path.is_file() or path.is_symlink():
        raise ValueError("Service configuration is missing or a symbolic link")
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key.replace("_", "").isalnum():
            raise ValueError("Invalid service configuration")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key in values:
            raise ValueError("Duplicate environment key: " + key)
        values[key] = value
    return values


def normalized_database_target(url: str):
    if not isinstance(url, str) or not url.startswith("postgresql+asyncpg://"):
        raise ValueError("Single-world mode must use PostgreSQL+asyncpg")
    parsed = make_url(url)
    host = (parsed.host or "").strip().lower()
    if not host or not parsed.database:
        raise ValueError("PostgreSQL host and database must be explicit")
    # Do NOT return, print or compare usernames/passwords: roles may differ.
    return (host, parsed.port or 5432, parsed.database)


def audit_pair(bot: dict, api: dict):
    """Validate deployment roles and topology before any network connection."""
    for role, env in (("bot", bot), ("api", api)):
        if env.get("ENABLE_PLATFORM_AUTH", "").lower() != "true":
            raise ValueError(role + " shared-platform authentication disabled")
        if env.get("ENVIRONMENT", "").lower() != "production":
            raise ValueError(role + " must use the production world identity guard")
        try:
            expected = env["EXPECTED_WORLD_ID"]
            if str(UUID(expected)) != expected:
                raise ValueError("noncanonical")
        except (KeyError, ValueError, TypeError):
            raise ValueError(role + " expected world identity absent or malformed")
    if bot.get("BOT_ONLY", "").lower() != "true" or bot.get("API_ONLY", "").lower() != "false" or bot.get("PORT") != "0":
        raise ValueError("Bot role must be BOT_ONLY with no HTTP port")
    if api.get("BOT_ONLY", "").lower() != "false" or api.get("API_ONLY", "").lower() != "true":
        raise ValueError("API role must be API_ONLY and must not start polling")
    if api.get("API_BIND_HOST") not in ("127.0.0.1", "::1"):
        raise ValueError("API must bind loopback only")
    try:
        port = int(api.get("PORT", "0"))
    except ValueError:
        raise ValueError("Invalid API port")
    if not 0 < port < 65536:
        raise ValueError("Invalid API port")
    if bot["EXPECTED_WORLD_ID"] != api["EXPECTED_WORLD_ID"]:
        raise ValueError("Bot and API refer to different world IDs")
    bot_db = normalized_database_target(bot.get("DATABASE_URL", ""))
    api_db = normalized_database_target(api.get("DATABASE_URL", ""))
    if bot_db != api_db:
        raise ValueError("Split brain: bot and API are configured for DIFFERENT databases")
    return bot["EXPECTED_WORLD_ID"], bot_db


async def verify_both_connections(bot: dict, api: dict):
    expected, target = audit_pair(bot, api)
    results = []
    for role in (bot, api):
        engine = create_async_engine(role["DATABASE_URL"], pool_pre_ping=True)
        try:
            async with engine.connect() as db:
                stamp = (await db.execute(select(SharedWorldBinding.__table__).where(
                    SharedWorldBinding.key == "primary"
                ))).mappings().one_or_none()
                if stamp is None or stamp["world_id"] != expected:
                    raise ValueError("World stamp mismatch: refusing deployment")
                actual_db = (await db.execute(text("select current_database()"))).scalar_one()
                if actual_db != target[2]:
                    raise ValueError("Connected to an unexpected physical database")
                addr = (await db.execute(text(
                    "select inet_server_addr()::text, inet_server_port()"
                ))).one()
                results.append((actual_db, tuple(addr), stamp["source_snapshot_sha256"]))
        finally:
            await engine.dispose()
    if results[0] != results[1]:
        raise ValueError("Bot and API connections resolve to different PostgreSQL hosts or snapshots")
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot-env", type=Path, default=Path("/etc/prestol-platform-bots.env"))
    parser.add_argument("--api-env", type=Path, default=Path("/etc/prestol-platform-api.env"))
    args = parser.parse_args()
    bot = read_environment(args.bot_env)
    api = read_environment(args.api_env)
    world = asyncio.run(verify_both_connections(bot, api))
    print("READ-ONLY SINGLE WORLD AUDIT: PASS")
    print("Both independent connections verified the same PostgreSQL world:", world)
    print("No service/route/database was changed.")


if __name__ == "__main__":
    main()
