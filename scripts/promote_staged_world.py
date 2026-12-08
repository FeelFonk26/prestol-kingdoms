#!/usr/bin/env python3
"""Guarded release of the *staged* fresh-world TG/VK deployment.

Never creates or deletes player data. Refuses ambiguous Nginx layouts and
rolls services and configuration back on an unsuccessful release.
Requires a local root terminal: --apply. Secrets are not printed.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "offline-release-check")
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from scripts.audit_shared_world import read_environment, verify_both_connections
from scripts.smoke_fresh_release import smoke_http, smoke_world

DOMAIN = "prestolkingdoms.duckdns.org"
REPO = Path("/opt/prestol-platform-pilot")
ROOT = Path("/etc")
API_ENV = ROOT / "prestol-platform-api.env"
BOT_ENV = ROOT / "prestol-platform-bots.env"
API_STAGED = ROOT / "prestol-platform-api.env.staged"
BOT_STAGED = ROOT / "prestol-platform-bots.env.staged"
API_UNIT = Path("/etc/systemd/system/prestol-platform-api.service")
BOT_UNIT = Path("/etc/systemd/system/prestol-platform-bots.service")
OLD_UNITS = ("prestol.service", "prestol-api.service")
API_SERVICE = "prestol-platform-api.service"
BOT_SERVICE = "prestol-platform-bots.service"


def run(*args: str) -> None:
    result = subprocess.run(args, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode:
        raise RuntimeError("Command failed: " + " ".join(args[:2]))


def state(service: str, action: str = "is-active") -> str:
    result = subprocess.run(("systemctl", action, service),
                            capture_output=True, text=True, check=False)
    return result.stdout.strip()


def is_active(service: str) -> bool:
    return state(service) == "active"


def close_brace(content: str, opening: int) -> int:
    """Index immediately following a balanced bracket block."""
    if content[opening] != "{":
        raise ValueError("Expected nginx opening brace")
    depth = 0
    for at in range(opening, len(content)):
        if content[at] == "{":
            depth += 1
        elif content[at] == "}":
            depth -= 1
            if depth == 0:
                return at + 1
    raise RuntimeError("Unbalanced nginx configuration")


def replace_server_health(content: str, new_location: str) -> str | None:
    matches = []
    for server in re.finditer(r"(?m)^\s*server\s*\{", content):
        start, end = server.start(), close_brace(content, server.end() - 1)
        body = content[start:end]
        name = re.search(r"(?m)\bserver_name\s+([^;]+);", body)
        if not name or DOMAIN not in name.group(1).split():
            continue
        if not (re.search(r"\blisten\s+[^;]*\b443\b", body)
                or re.search(r"\bssl_certificate\s+", body)):
            continue
        if "include /etc/nginx/snippets/prestol-pilot.conf;" not in body:
            raise RuntimeError("HTTPS site does not contain the existing pilot include")
        matches.append((start, end, body))
    if not matches:
        return None
    if len(matches) != 1:
        raise RuntimeError("Ambiguous HTTPS Nginx server for Prestol")
    start, end, body = matches[0]
    exact = list(re.finditer(
        r"(?m)^\s*location\s*=\s*/api/health\s*\{", body
    ))
    if len(exact) > 1:
        raise RuntimeError("Duplicate existing Nginx health location")
    if exact:
        match = exact[0]
        location_end = close_brace(body, match.end() - 1)
        altered = body[:match.start()] + "\n" + new_location + "\n" + body[location_end:]
    else:
        altered = body[:-1] + "\n" + new_location + "\n}\n"
    return content[:start] + altered + content[end:]


def nginx_target() -> tuple[Path, str, str]:
    health = (REPO / "deploy/nginx-shared-health.conf").read_text()
    if "location = /api/health {" not in health:
        raise RuntimeError("Missing reviewed shared health location")
    candidates = []
    scan = list(Path("/etc/nginx/sites-enabled").glob("*"))
    scan.extend(Path("/etc/nginx/conf.d").glob("*.conf"))
    seen = set()
    for path in scan:
        if not path.is_file():
            continue
        real = path.resolve()
        if real in seen:
            continue
        seen.add(real)
        if not str(real).startswith("/etc/nginx/"):
            raise RuntimeError("Unexpected site outside /etc/nginx")
        original = real.read_text(encoding="utf-8")
        updated = replace_server_health(original, health)
        if updated is not None:
            candidates.append((real, original, updated))
    if len(candidates) != 1:
        raise RuntimeError("Prestol HTTPS site not uniquely identified")
    return candidates[0]


async def verify_staging() -> str:
    bot, api = read_environment(BOT_STAGED), read_environment(API_STAGED)
    if bot.get("VK_GROUP_ID") != "243882777":
        raise RuntimeError("Unexpected VK group ID")
    if not bot.get("VK_COMMUNITY_TOKEN"):
        raise RuntimeError("VK community token missing")
    if api.get("BOT_TOKEN") != bot.get("BOT_TOKEN"):
        raise RuntimeError("Telegram bot token differs between workers")
    if not api.get("DATABASE_URL", "").startswith("postgresql+asyncpg://"):
        raise RuntimeError("Staged world is not PostgreSQL")
    old = read_environment(API_ENV)
    if old.get("DATABASE_URL") == api.get("DATABASE_URL"):
        raise RuntimeError("New world must not reuse the old pilot database")
    world = await smoke_world(bot, api)
    engine = create_async_engine(api["DATABASE_URL"])
    try:
        async with engine.connect() as conn:
            for table in ("users", "platform_identities", "gameplay_receipts"):
                result = await conn.scalar(text(f'SELECT COUNT(*) FROM "{table}"'))
                if result:
                    raise RuntimeError("New world contains data before first public release")
    finally:
        await engine.dispose()
    return world


def protected_install(staged: Path, active: Path) -> None:
    import grp
    group = grp.getgrnam("prestol").gr_gid
    temp = Path(str(active) + ".release-tmp")
    if temp.exists():
        raise RuntimeError("Existing temporary service configuration")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchown(fd, 0, group)
        with os.fdopen(fd, "wb") as sink, staged.open("rb") as source:
            shutil.copyfileobj(source, sink)
            sink.flush()
            os.fsync(sink.fileno())
        temp.chmod(0o640)
        os.replace(temp, active)
    finally:
        temp.unlink(missing_ok=True)


def prereqs() -> tuple[Path, str, str]:
    if os.geteuid() != 0:
        raise RuntimeError("Root required to manage local systemd and Nginx")
    for item in (API_ENV, BOT_ENV, API_STAGED, BOT_STAGED, API_UNIT):
        if not item.is_file() or item.is_symlink():
            raise RuntimeError("Missing or invalid required local config: " + item.name)
    if BOT_UNIT.exists() and BOT_UNIT.read_text() != (
            REPO / "deploy/prestol-platform-bots.service").read_text():
        raise RuntimeError("Existing bot unit differs from reviewed release")
    if is_active(BOT_SERVICE):
        raise RuntimeError("New bot service is already running")
    for unit in (*OLD_UNITS, API_SERVICE):
        if not is_active(unit):
            raise RuntimeError("Expected old/pilot service not active: " + unit)
    run("nginx", "-t")
    return nginx_target()


def start_api_check() -> None:
    for _ in range(12):
        if is_active(API_SERVICE):
            try:
                asyncio.run(smoke_http("http://127.0.0.1:8099"))
                return
            except Exception:
                pass
        time.sleep(1)
    raise RuntimeError("New API did not pass local HTTP release checks")


def rollback(backup: Path, site: Path, bot_unit_created: bool,
             old_enabled: dict[str, bool]) -> None:
    """Best-effort restoration. Never delete new PostgreSQL or world data."""
    errors = []
    def attempt(*args: str) -> None:
        try:
            run(*args)
        except Exception:
            errors.append(" ".join(args[:2]))

    attempt("systemctl", "stop", BOT_SERVICE)
    attempt("systemctl", "disable", BOT_SERVICE)
    attempt("systemctl", "stop", API_SERVICE)
    if (backup / "api.env").is_file():
        shutil.copy2(backup / "api.env", API_ENV)
    if (backup / "bots.env").is_file():
        shutil.copy2(backup / "bots.env", BOT_ENV)
    if (backup / "site.conf").is_file():
        shutil.copy2(backup / "site.conf", site)
    if bot_unit_created:
        BOT_UNIT.unlink(missing_ok=True)
    attempt("systemctl", "daemon-reload")
    attempt("systemctl", "start", API_SERVICE)
    for unit in OLD_UNITS:
        if old_enabled.get(unit):
            attempt("systemctl", "enable", unit)
        attempt("systemctl", "start", unit)
    attempt("nginx", "-t")
    attempt("systemctl", "reload", "nginx")
    if errors:
        print("ROLLBACK PARTIAL: manual attention needed:", ", ".join(errors))
    else:
        print("ROLLBACK COMPLETE: old services and HTTPS settings restored")
    print("New PostgreSQL and staged env files were preserved for diagnosis")


def promote() -> None:
    site, original, updated = prereqs()
    world = asyncio.run(verify_staging())
    print("PREFLIGHT: PASS; fresh world:", world)
    print("Prestol HTTPS site:", site)
    old_enabled = {name: state(name, "is-enabled") == "enabled" for name in OLD_UNITS}
    bot_unit_created = not BOT_UNIT.exists()
    backup = Path("/root/prestol-backups") / (
        "tg-vk-cutover-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    )
    backup.mkdir(mode=0o700, parents=True, exist_ok=False)
    backup.chmod(0o700)
    shutil.copy2(API_ENV, backup / "api.env")
    (backup / "api.env").chmod(0o600)
    shutil.copy2(BOT_ENV, backup / "bots.env")
    (backup / "bots.env").chmod(0o600)
    shutil.copy2(site, backup / "site.conf")
    try:
        # Health route is pointed at the *already running* pilot :8099.
        # Nginx validates the entire active configuration before reloading.
        site.write_text(updated, encoding="utf-8")
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")

        # Stop legacy SQLite writers and Telegram polling before new workers.
        for unit in OLD_UNITS:
            run("systemctl", "disable", "--now", unit)
        run("systemctl", "stop", API_SERVICE)
        protected_install(API_STAGED, API_ENV)
        protected_install(BOT_STAGED, BOT_ENV)
        if bot_unit_created:
            shutil.copy2(REPO / "deploy/prestol-platform-bots.service", BOT_UNIT)
            BOT_UNIT.chmod(0o644)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", API_SERVICE)
        start_api_check()
        # Both local and public endpoints must serve the new release.
        asyncio.run(smoke_http("https://" + DOMAIN, public=True))
        run("systemctl", "enable", "--now", BOT_SERVICE)
        time.sleep(3)
        if not is_active(BOT_SERVICE) or not is_active(API_SERVICE):
            raise RuntimeError("New bot or API service did not remain active")
        if any(is_active(unit) for unit in OLD_UNITS):
            raise RuntimeError("Legacy poller or API unexpectedly restarted")
        print("SHARED TG/VK VPS CUTOVER: PASS")
        print("Both workers use world:", world)
        print("Local and public HTTP release: PASS")
        print("Old services: STOPPED; new API and TG/VK worker: ACTIVE")
        print("Backups in:", backup)
        print("Still needed: signed live logins in both Telegram and VK")
    except Exception as error:
        print("CUTOVER FAILED:", type(error).__name__)
        rollback(backup, site, bot_unit_created, old_enabled)
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Switch production services after strict preflight and backups")
    args = parser.parse_args()
    if not args.apply:
        prereqs()
        world = asyncio.run(verify_staging())
        print("SHARED TG/VK CUTOVER PREFLIGHT: PASS")
        print("World UUID:", world)
        print("No service, Nginx or environment has been changed")
        return
    promote()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Avoid leaking database credentials in SQLAlchemy exception strings.
        print("CUTOVER BLOCKED:", type(exc).__name__)
        print("Review previous PASS/ROLLBACK status; do not guess or retry blindly")
        raise SystemExit(1)
