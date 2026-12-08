#!/usr/bin/env python3
"""Read-only smoke test of the NEW shared TG/VK world on a VPS.

Verifies two independently configured PostgreSQL connections, new-world
provenance, schema, HTTP static assets and unauthenticated endpoint rejection.
Never sends bot messages, signs player logins, modifies a database or prints
tokens / DSNs. It does NOT replace real signed TG/VK device testing.
"""
import argparse
import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import ClientSession, ClientTimeout, ClientConnectorError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

os.environ.setdefault("BOT_TOKEN", "read-only-shared-world-smoke")
from database.models.platform_identity import SharedWorldBinding
from scripts.audit_shared_world import read_environment, verify_both_connections
from scripts.bootstrap_fresh_world import FRESH_WORLD_NO_SNAPSHOT
from services.deployment_checks import validate_world_schema

STATIC_ROUTES = (
    "/pilot/game",
    "/pilot/style.css",
    "/pilot/platform-auth.js",
    "/pilot/shared-game.js",
    "/pilot/world-map.js",
    "/pilot/world-map.css",
    "/pilot/components/world-ru.html",
    "/pilot/components/market-ru.html",
    "/pilot/components/raids-ru.html",
    "/pilot/components/rewards-ru.html",
)
# A 200 response can still be a stale pre-market integration page.
# Insist on concrete release markers, not just "some HTML/JS was returned".
REQUIRED_RELEASE_MARKERS = {
    "/pilot/game": (b'data-tab="tab-market"', b'data-tab="tab-raids"', b'id="wheel-overlay"', b'id="streak-overlay"', b'id="guide-overlay"', b'id="user-avatar-img"', b'data-tab="tab-world"', '>ИГРОК</span>'.encode('utf-8'), b'src="world-map.js"'),
    "/pilot/shared-game.js": (b'function refreshMarket(', b'market_buy', b'spinFortuneWheel(', b'renderStreak(', b'loadProfileAvatar(', b"showDialog('guide-overlay'", b"PrestolWorldMap?.mount?.()"),
    "/pilot/world-map.js": (b'function mount()', b'panWithinBounds', 'Великий Новгород'.encode('utf-8')),
    "/pilot/world-map.css": (b'#world-map{', b'.world-city'),
    "/pilot/components/world-ru.html": (b'id="world-map-stage"', 'Границы государств'.encode('utf-8')),
    "/pilot/platform-auth.js": (b'market: () => request(', b'avatar: async'),
    "/pilot/components/market-ru.html": (b'id="btn-market-sell"',),
}
RESTRICTED_ROUTES = (
    "/api/auth/me",
    "/api/player/profile",
    "/api/player/avatar",
    "/api/player/market",
    "/api/player/leaderboard",
    "/api/player/world",
)


def safe_origin(value: str, *, public: bool) -> str:
    parsed = urlsplit(value)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or
            parsed.path not in ("", "/")):
        raise ValueError("Only a bare URL origin may be supplied")
    if public:
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Public origin must use HTTPS")
    elif parsed.scheme != "http" or parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Local origin must be loopback HTTP")
    return value.rstrip("/")


async def smoke_http(origin: str, *, public: bool = False,
                     startup_retries: int = 12) -> int:
    """GET only. Allow systemd a bounded startup window, never mask bad health."""
    origin = safe_origin(origin, public=public)
    if not 1 <= startup_retries <= 30:
        raise ValueError("Invalid startup retry count")
    timeout = ClientTimeout(total=8)
    checked = 0
    async with ClientSession(timeout=timeout, trust_env=False) as http:
        for attempt in range(startup_retries):
            try:
                async with http.get(origin + "/api/health", allow_redirects=False) as response:
                    if response.status != 200 or response.headers.get("X-Prestol-Platform") != "shared":
                        raise RuntimeError("BLOCKED: shared API health not routed to the NEW service")
                    health = await response.json()
                    if health.get("status") != "ok":
                        raise RuntimeError("BLOCKED: shared API health payload invalid")
                    checked += 1
                break
            except ClientConnectorError:
                if attempt + 1 == startup_retries:
                    raise RuntimeError(
                        "BLOCKED: shared API is not listening after the startup window"
                    ) from None
                await asyncio.sleep(1)
        for path in STATIC_ROUTES:
            async with http.get(origin + path, allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError("BLOCKED: shared Mini App asset unavailable: " + path)
                if (path in ("/pilot/game", "/pilot/style.css",
                             "/pilot/platform-auth.js", "/pilot/shared-game.js",
                             "/pilot/world-map.js", "/pilot/world-map.css") and
                        response.headers.get("Cache-Control", "") != "no-store"):
                    raise RuntimeError("BLOCKED: Mini App executable asset cached unexpectedly: " + path)
                content = await response.read()
                if not content:
                    raise RuntimeError("BLOCKED: shared Mini App asset empty: " + path)
                if any(marker not in content for marker in REQUIRED_RELEASE_MARKERS.get(path, ())):
                    raise RuntimeError("BLOCKED: stale shared Mini App release: " + path)
                checked += 1
        for path in RESTRICTED_ROUTES:
            async with http.get(origin + path, allow_redirects=False) as response:
                if response.status != 401:
                    raise RuntimeError("BLOCKED: unauthenticated endpoint exposed: " + path)
                checked += 1
    return checked


async def smoke_world(bot_environment: dict, api_environment: dict) -> str:
    """Verify actual world stamp and full ORM schema via the API credentials."""
    world = await verify_both_connections(bot_environment, api_environment)
    engine = create_async_engine(api_environment["DATABASE_URL"], pool_pre_ping=True)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        await validate_world_schema(sessions)
        async with engine.connect() as connection:
            provenance = (await connection.execute(
                select(SharedWorldBinding.source_snapshot_sha256)
                .where(SharedWorldBinding.key == "primary")
            )).scalar_one()
        if provenance != FRESH_WORLD_NO_SNAPSHOT:
            raise RuntimeError("BLOCKED: connected world is a legacy import, not a fresh start")
        return world
    finally:
        await engine.dispose()


async def audit(bot_path: Path, api_path: Path, local_origin: str,
                public_origin: str | None = None):
    bot = read_environment(bot_path)
    api = read_environment(api_path)
    world = await smoke_world(bot, api)
    local_count = await smoke_http(local_origin)
    public_count = await smoke_http(public_origin, public=True) if public_origin else 0
    return world, local_count, public_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bot-env", type=Path,
                        default=Path("/etc/prestol-platform-bots.env"))
    parser.add_argument("--api-env", type=Path,
                        default=Path("/etc/prestol-platform-api.env"))
    parser.add_argument("--local-origin", default="http://127.0.0.1:8099")
    parser.add_argument("--public-origin", default=None,
                        help="Optional HTTPS origin AFTER new Nginx health route is active")
    args = parser.parse_args()
    world, local, public = asyncio.run(audit(
        args.bot_env, args.api_env, args.local_origin, args.public_origin
    ))
    print("SHARED TG/VK RELEASE PREFLIGHT: PASS")
    print("World UUID:", world)
    print("Local HTTP checks:", local, "Public HTTPS checks:", public)
    print("Still required: signed in-app Telegram/VK login and link flow on real devices.")
    print("No data, bot tokens, services or Nginx configuration was modified.")


if __name__ == "__main__":
    main()
