#!/usr/bin/env python3
"""Safely stage a NEW TG/VK PostgreSQL world on a VPS without switching live services.

Run as root from a trusted, updated deployment checkout. No old database,
running service, existing environment file, or Nginx configuration is changed.
Secrets stay in the protected local environment files and are never printed.
"""
from __future__ import annotations

import asyncio
import os
import re
import secrets
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy.engine import make_url

from scripts.audit_shared_world import read_environment, verify_both_connections
from scripts.bootstrap_fresh_world import bootstrap_fresh_world
from core.config import Settings
from services.deployment_checks import validate_deployment

CURRENT_API = Path("/etc/prestol-platform-api.env")
CURRENT_BOT = Path("/etc/prestol-platform-bots.env")
STAGED_API = Path("/etc/prestol-platform-api.env.staged")
STAGED_BOT = Path("/etc/prestol-platform-bots.env.staged")
MINI_APP_URL = "https://prestolkingdoms.duckdns.org/pilot/game"


def require(value: str | None, label: str) -> str:
    if not value or value.startswith("<"):
        raise RuntimeError("Missing required setting: " + label)
    if "\r" in value or "\n" in value:
        raise RuntimeError("Multiline configuration is not supported: " + label)
    return value


def postgres_sql(statement: str, port: int) -> None:
    """Run SQL only as the local postgres admin through stdin, not argv."""
    command = [
        "runuser", "-u", "postgres", "--", "psql",
        "-X", "--no-psqlrc", "-q", "-v", "ON_ERROR_STOP=1", "-p", str(port), "postgres",
    ]
    done = subprocess.run(
        command, input=statement + "\n", text=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False,
    )
    if done.returncode:
        raise RuntimeError("Local PostgreSQL administrator rejected the operation")


def protected_write(path: Path, values: dict[str, str]) -> None:
    """Create exclusive protected staging file; never overwrite a service file."""
    import grp

    gid = grp.getgrnam("prestol").gr_gid
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(str(path), flags, 0o600)
    try:
        os.fchown(fd, 0, gid)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for key, value in values.items():
                if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
                    raise ValueError("Invalid environment setting name")
                require(value, key)
                stream.write(f"{key}={value}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(path, 0o640)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main() -> None:
    if os.geteuid() != 0:
        raise RuntimeError("Must run as root to create a protected PostgreSQL world")
    if not CURRENT_API.is_file() or not CURRENT_BOT.is_file():
        raise RuntimeError("Existing API or VK-token configuration not found")
    if CURRENT_API.is_symlink() or CURRENT_BOT.is_symlink():
        raise RuntimeError("Refusing symbolic-link service configuration")
    if STAGED_API.exists() or STAGED_BOT.exists():
        raise RuntimeError("Staged release already exists; refusing to overwrite")
    if not Path("/etc/systemd/system/prestol-platform-api.service").exists():
        raise RuntimeError("Platform API service was not installed")
    if not Path("/opt/prestol-platform-pilot/.venv/bin/python").exists():
        raise RuntimeError("Deployment virtual environment is missing")

    api_old = read_environment(CURRENT_API)
    bot_old = read_environment(CURRENT_BOT)
    vk_token = require(bot_old.get("VK_COMMUNITY_TOKEN"), "VK_COMMUNITY_TOKEN")
    group_id = require(bot_old.get("VK_GROUP_ID"), "VK_GROUP_ID")
    if not group_id.isdecimal() or int(group_id) <= 0:
        raise RuntimeError("VK_GROUP_ID must be a positive numeric community ID")
    telegram_token = require(api_old.get("BOT_TOKEN"), "BOT_TOKEN")
    app_secret = require(api_old.get("VK_APP_SECRET"), "VK_APP_SECRET")
    app_id = require(api_old.get("VK_APP_ID", "54935736"), "VK_APP_ID")

    old_url = make_url(require(api_old.get("DATABASE_URL"), "DATABASE_URL"))
    if not old_url.drivername.startswith("postgresql"):
        raise RuntimeError("Existing pilot API does not use PostgreSQL")
    if (old_url.host or "").lower() not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("Cannot create a local PostgreSQL world for a remote server")
    port = old_url.port or 5432

    suffix = datetime.now(timezone.utc).strftime("%Y%m%d") + "_" + secrets.token_hex(3)
    db_name = "prestol_world_" + suffix
    role_name = "prestol_w_" + suffix
    # URL-safe password; PostgreSQL password never appears in logs or commands.
    password = secrets.token_urlsafe(36)
    from sqlalchemy.engine import URL
    target_url = URL.create(
        "postgresql+asyncpg",
        username=role_name, password=password,
        host="127.0.0.1", port=port, database=db_name,
    ).render_as_string(hide_password=False)

    common = {
        "BOT_TOKEN": telegram_token,
        "BOT_USERNAME": "PrestolKingdomsBot",
        "DATABASE_URL": target_url,
        "VK_APP_ID": str(app_id),
        "VK_APP_SECRET": app_secret,
        "ENABLE_PLATFORM_AUTH": "true",
        "ENVIRONMENT": "production",
        "MINI_APP_URL": MINI_APP_URL,
        "API_BIND_HOST": "127.0.0.1",
    }

    # Validate the production role settings BEFORE creating any database.
    demo_world = "11111111-1111-4111-8111-111111111111"
    draft_api = dict(common, API_ONLY="true", BOT_ONLY="false",
                     PORT="8099", EXPECTED_WORLD_ID=demo_world)
    draft_bot = dict(common, VK_COMMUNITY_TOKEN=vk_token,
                     VK_GROUP_ID=group_id, API_ONLY="false", BOT_ONLY="true",
                     PORT="0", EXPECTED_WORLD_ID=demo_world)
    for env in (draft_api, draft_bot):
        validate_deployment(Settings(_env_file=None, **env))

    print("Local credentials and deployment settings: PASS")
    print("Creating a NEW PostgreSQL role and database; old data untouched.")
    # Identifiers are generated exclusively by the script, without user input.
    postgres_sql(f'CREATE ROLE "{role_name}" LOGIN PASSWORD ' +
                 "'" + password.replace("'", "''") + "';", port)
    postgres_sql(f'CREATE DATABASE "{db_name}" OWNER "{role_name}";', port)

    world_id = asyncio.run(bootstrap_fresh_world(target_url))
    UUID(world_id)
    draft_api["EXPECTED_WORLD_ID"] = world_id
    draft_bot["EXPECTED_WORLD_ID"] = world_id
    protected_write(STAGED_API, draft_api)
    protected_write(STAGED_BOT, draft_bot)
    asyncio.run(verify_both_connections(
        read_environment(STAGED_BOT), read_environment(STAGED_API)
    ))

    print("STAGED SHARED WORLD: PASS")
    print("World UUID:", world_id)
    print("NEW database:", db_name)
    print("NEW PostgreSQL role:", role_name)
    print("Bot and API staging environments agree: YES")
    print("Old API environment, SQLite, PostgreSQL, services, Nginx: UNCHANGED")
    print("Bot activation: NOT PERFORMED")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never print SQLAlchemy's URL-containing errors or database passwords.
        print("STAGING BLOCKED:", type(exc).__name__)
        print("No running service or existing environment was switched.")
        raise SystemExit(1)
