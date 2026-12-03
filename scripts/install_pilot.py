#!/usr/bin/env python3
"""Stage a separate VK/TG Pilot on the existing VPS, without touching live services.

Run only as root on the intended VPS after reading the rollout checklist.
Preflight exits BEFORE any changes if credentials, backups or ports are missing.
Does NOT switch Telegram/VK menus, and the staging PostgreSQL is a SNAPSHOT,
not continuously synchronized with the original SQLite game.
"""
from __future__ import annotations

import os
import getpass
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen
from urllib.error import URLError

LIVE = Path("/opt/prestol-kingdoms")
PILOT = Path("/opt/prestol-platform-pilot")
SNAPSHOT = Path("/root/prestol-backups/prestol-20261203-095724.sqlite")
ENV_OUT = Path("/etc/prestol-platform-api.env")
SYSTEMD = Path("/etc/systemd/system/prestol-platform-api.service")
SNIPPET = Path("/etc/nginx/snippets/prestol-pilot.conf")
DOMAIN = "prestolkingdoms.duckdns.org"
ROLE = "prestol_platform_pilot"
DATABASE = "prestol_platform_pilot"
PORT = 8099


def run(cmd, *, input=None, env=None, cwd=None, capture=False):
    return subprocess.run(cmd, input=input, env=env, cwd=cwd,
                          text=True, check=True, stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)


def source_environment(path: Path):
    result = {}
    for raw in path.read_text().splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.strip() not in ("BOT_TOKEN", "VK_APP_SECRET", "VK_APP_ID", "VK_GROUP_ID"):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key.strip()] = value
    return result


def ensure_vk_secret(auth: dict[str, str]) -> None:
    """Get the VK Mini App secure key, never via chat, logs, or shell history.

    An existing server config can supply it. Otherwise ask once on the user's
    interactive SSH terminal with input echo disabled (getpass /dev/tty).
    """
    if auth.get("VK_APP_SECRET"):
        return
    if not sys.stdin.isatty():
        raise RuntimeError(
            "VK_APP_SECRET is missing and installer is not in an interactive SSH terminal"
        )
    print(
        "VK Mini App #54935736 requires its protected Secure Key. "
        "Open dev.vk.com > your Mini App > Разработка > Ключи доступа > "
        "Защищённый ключ. Paste the key only at the hidden SSH prompt; "
        "NEVER send it to ChatGPT.",
        file=sys.stderr,
    )
    secret = getpass.getpass("VK Secure Key (hidden input): ")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{12,256}", secret):
        raise RuntimeError("VK Secure Key format is invalid or empty; no changes made")
    auth["VK_APP_SECRET"] = secret


def nginx_ssl_host(text: str, host: str):
    """Return one insertion offset into a simple server block, else fail closed."""
    candidates = []
    for m in re.finditer(r"(?m)\bserver\s*\{", text):
        depth = 1
        end = m.end()
        while end < len(text) and depth:
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
            end += 1
        if depth:
            continue
        block = text[m.end():end - 1]
        name = re.search(r"(?m)\bserver_name\s+([^;]+);", block)
        if not name or host not in name.group(1).split():
            continue
        if not re.search(r"\blisten\s+[^;]*443\b|\bssl_certificate\s+", block):
            continue
        if re.search(r"\binclude\s+/etc/nginx/snippets/prestol-pilot\.conf\s*;", block):
            raise RuntimeError("Pilot nginx include already exists")
        candidates.append(m.end() + name.end())
    if len(candidates) != 1:
        raise RuntimeError("HTTPS nginx vhost is ambiguous; refusing to edit nginx")
    return candidates[0]


def check():
    if os.geteuid() != 0:
        raise RuntimeError("root required to provision a separate systemd service")
    from grp import getgrnam
    try:
        getgrnam("prestol")
    except KeyError:
        raise RuntimeError("Missing prestol Linux group")
    for app in ("git", "python3", "runuser", "psql", "nginx", "systemctl"):
        if not shutil.which(app):
            raise RuntimeError("Missing executable: " + app)
    for service in ("nginx", "prestol", "prestol-api", "postgresql"):
        if run(["systemctl", "is-active", service], capture=True).stdout.strip() != "active":
            raise RuntimeError("Live service unavailable; refusing to install: " + service)
    if ENV_OUT.exists() or SYSTEMD.exists() or SNIPPET.exists():
        raise RuntimeError("Pilot service/config already exists; do not overwrite an existing deployment")
    # Only resume after a clone + pip stage, before any PostgreSQL creation.
    if PILOT.exists() and (
        PILOT.is_symlink() or not PILOT.is_dir()
        or not (PILOT / ".git").is_dir()
        or not (PILOT / ".venv/bin/python").is_file()
    ):
        raise RuntimeError("Unknown pilot directory state; refusing overwrite")
    if not SNAPSHOT.is_file():
        raise RuntimeError("Validated snapshot missing at " + str(SNAPSHOT))
    with sqlite3.connect(SNAPSHOT.as_uri() + "?mode=ro", uri=True) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Snapshot has integrity errors")
        counts = {name: db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
                  for name in ("users", "user_armies", "user_bases")}
    if not counts["users"] or len(set(counts.values())) != 1:
        raise RuntimeError("Snapshot accounts/armies/bases mismatch")
    with socket.socket() as test:
        if test.connect_ex(("127.0.0.1", PORT)) == 0:
            raise RuntimeError("Port 8099 is already occupied")
    auth = source_environment(LIVE / ".env")
    if not auth.get("BOT_TOKEN"):
        raise RuntimeError("Existing BOT_TOKEN absent; no launch possible")
    db_names = run(["runuser", "-u", "postgres", "--", "psql", "-d", "postgres", "-Atc",
                    "SELECT datname FROM pg_database WHERE datname='" + DATABASE + "'"], capture=True)
    roles = run(["runuser", "-u", "postgres", "--", "psql", "-d", "postgres", "-Atc",
                 "SELECT rolname FROM pg_roles WHERE rolname='" + ROLE + "'"], capture=True)
    if db_names.stdout.strip() or roles.stdout.strip():
        raise RuntimeError("Staging PostgreSQL role or DB already exists; refusing overwrite")
    if not Path("/etc/nginx/sites-enabled").is_dir():
        raise RuntimeError("Cannot safely identify active Nginx site")
    match = []
    for candidate in list(Path("/etc/nginx/sites-enabled").iterdir()) + list(Path("/etc/nginx/conf.d").glob("*.conf")):
        if candidate.is_file():
            try:
                offset = nginx_ssl_host(candidate.read_text(), DOMAIN)
            except RuntimeError as err:
                if "ambiguous" not in str(err):
                    raise
                continue
            match.append((candidate.resolve(), offset))
    if len(match) != 1:
        raise RuntimeError("Nginx HTTPS site not unambiguously found. No changes were made.")
    # Prompt for missing VK key only after all other read-only checks pass.
    ensure_vk_secret(auth)
    return auth, counts, match[0][0]


def http_check(url, expected, *, contains=None):
    try:
        with urlopen(url, timeout=8) as response:
            if response.status != expected:
                raise RuntimeError(f"HTTP {url} expected {expected}, got {response.status}")
            if contains is not None and contains not in response.read(65536):
                raise RuntimeError("HTTP returned unexpected content on protected route")
    except URLError as error:
        if getattr(error, "code", None) == expected:
            return
        raise


def install():
    auth, counts, nginx_path = check()
    http_check("https://" + DOMAIN + "/api/health", 200)
    print("Preflight passed: services active, snapshot verified, 8099 free, "
          "PostgreSQL ready, nginx site detected.")
    print("Snapshot counts: " + ", ".join(f"{key}={value}" for key, value in counts.items()))
    # Git refuses access to prestol-owned /opt/prestol-kingdoms as root
    # (dubious ownership). Respect that protection; never add safe.directory.
    from pwd import getpwuid
    from urllib.parse import urlsplit
    owner = getpwuid(LIVE.stat().st_uid).pw_name
    if owner in ("root", "nobody"):
        raise RuntimeError("Unexpected owner of live checkout; refusing")
    origin = run(["runuser", "-u", owner, "--", "git", "-C", str(LIVE),
                  "remote", "get-url", "origin"], capture=True).stdout.strip()
    if not origin:
        raise RuntimeError("Live repository has no origin URL")
    if origin.startswith(("http://", "https://")) and urlsplit(origin).username:
        raise RuntimeError("Git origin embeds credentials; staging clone refused")
    # Clone as the original checkout owner. A verified incomplete installation
    # can be fast-forwarded in place; never reset or overwrite local changes.
    env_git = os.environ.copy()
    env_git["GIT_TERMINAL_PROMPT"] = "0"
    expected_commit = os.environ.get("PRESTOL_PILOT_COMMIT")
    if PILOT.exists():
        if PILOT.stat().st_uid != LIVE.stat().st_uid:
            raise RuntimeError("Partial pilot checkout owner mismatch; refusing")
        pilot_git = ["runuser", "-u", owner, "--", "git", "-C", str(PILOT)]
        remote = run(pilot_git + ["remote", "get-url", "origin"],
                     env=env_git, capture=True).stdout.strip()
        branch = run(pilot_git + ["branch", "--show-current"],
                     env=env_git, capture=True).stdout.strip()
        dirty = run(pilot_git + ["status", "--porcelain", "--untracked-files=no"],
                    env=env_git, capture=True).stdout.strip()
        if remote != origin or branch != "feat/platform-auth" or dirty:
            raise RuntimeError("Partial checkout modified or wrong origin/branch; refusing")
        run(pilot_git + ["fetch", "origin", "feat/platform-auth"], env=env_git)
        fetched = run(pilot_git + ["rev-parse", "FETCH_HEAD"],
                      env=env_git, capture=True).stdout.strip()
        if not expected_commit or fetched != expected_commit:
            raise RuntimeError("Partial checkout revision changed; refusing to resume")
        run(pilot_git + ["merge", "--ff-only", "FETCH_HEAD"], env=env_git)
        print("Verified and fast-forwarded the previously prepared pilot checkout.")
    else:
        PILOT.mkdir(mode=0o750)
        run(["chown", owner + ":" + owner, str(PILOT)])
        try:
            run(["runuser", "-u", owner, "--", "git", "clone",
                 "--single-branch", "--depth", "1", "--branch", "feat/platform-auth",
                 origin, str(PILOT)], env=env_git)
        except subprocess.CalledProcessError:
            shutil.rmtree(PILOT)
            raise
        run(["python3", "-m", "venv", str(PILOT / ".venv")])
    actual_commit = run(["runuser", "-u", owner, "--", "git",
                         "-C", str(PILOT), "rev-parse", "HEAD"],
                        capture=True).stdout.strip()
    if not expected_commit or actual_commit != expected_commit:
        raise RuntimeError("Pilot code changed since review; refusing to execute")
    python = str(PILOT / ".venv/bin/python")
    run([python, "-m", "pip", "install", "-r", str(PILOT / "requirements.txt")])
    run([python, "-m", "scripts.sqlite_to_postgres_pilot", "--source", str(SNAPSHOT)],
        cwd=str(PILOT), env={**os.environ, "BOT_TOKEN": "migration-only",
                            "DATABASE_URL": "sqlite+aiosqlite:///:memory:"})
    password = secrets.token_urlsafe(36)
    role_sql = (
        "CREATE ROLE " + ROLE + " LOGIN PASSWORD '" + password + "';\n"
        "CREATE DATABASE " + DATABASE + " OWNER " + ROLE + ";\n"
    )
    run(["runuser", "-u", "postgres", "--", "psql", "-d", "postgres",
         "-v", "ON_ERROR_STOP=1", "-f", "-"], input=role_sql)
    url = ("postgresql+asyncpg://" + ROLE + ":" + quote(password, safe="")
           + "@127.0.0.1:5432/" + DATABASE)
    migrate_env = {**os.environ, "BOT_TOKEN": "migration-only",
                   "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
                   "PILOT_DATABASE_URL": url}
    run([python, "-m", "scripts.sqlite_to_postgres_pilot",
         "--source", str(SNAPSHOT), "--copy"], cwd=str(PILOT), env=migrate_env)
    from grp import getgrnam
    # Keep pilot credentials in their own /etc file rather than modifying
    # access control on an existing /etc/prestol directory.
    vk_app_id = auth.get("VK_APP_ID") or "54935736"
    env_text = (
        "BOT_TOKEN=" + auth["BOT_TOKEN"] + "\n"
        "DATABASE_URL=" + url + "\n"
        "BOT_USERNAME=PrestolKingdomsBot\n"
        "VK_APP_ID=" + vk_app_id + "\n"
        + ("VK_GROUP_ID=" + auth["VK_GROUP_ID"] + "\n"
           if auth.get("VK_GROUP_ID", "").isdigit()
           and int(auth["VK_GROUP_ID"]) > 0 else "")
        + "VK_APP_SECRET=" + auth["VK_APP_SECRET"] + "\n"
        "ENABLE_PLATFORM_AUTH=true\nAPI_ONLY=true\n"
        "PORT=8099\nAPI_BIND_HOST=127.0.0.1\n"
        "MINI_APP_URL=https://" + DOMAIN + "/pilot/game\n"
    )
    # Never echo the .env content to logs or subprocess command arguments.
    fd = os.open(ENV_OUT, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o640)
    try:
        with os.fdopen(fd, "w") as env_file:
            env_file.write(env_text)
        os.chown(ENV_OUT, 0, getgrnam("prestol").gr_gid)
    except Exception:
        ENV_OUT.unlink(missing_ok=True)
        raise
    run(["chown", "-R", "prestol:prestol", str(PILOT)])
    SYSTEMD.write_text((PILOT / "deploy/prestol-platform-api.service").read_text())
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "start", "prestol-platform-api.service"])
    for _ in range(10):
        try:
            http_check("http://127.0.0.1:8099/pilot/game", 200, contains=b'src="shared-game.js"')
            http_check("http://127.0.0.1:8099/pilot/style.css", 200)
            break
        except (URLError, RuntimeError):
            time.sleep(1)
    else:
        raise RuntimeError("Staging API failed local smoke test; check new service logs")

    # The only existing file we change is the target HTTPS nginx site;
    # snapshot and restore it automatically if validation or reload fails.
    from datetime import datetime, timezone
    backup = nginx_path.with_name(nginx_path.name + ".prestol-pilot-backup-"
        + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"))
    shutil.copy2(nginx_path, backup)
    SNIPPET.write_text((PILOT / "deploy/nginx-pilot-locations.conf").read_text())
    original = nginx_path.read_text()
    offset = nginx_ssl_host(original, DOMAIN)
    updated = original[:offset] + "\n    include /etc/nginx/snippets/prestol-pilot.conf;\n" + original[offset:]
    try:
        nginx_path.write_text(updated)
        run(["nginx", "-t"])
        run(["systemctl", "reload", "nginx"])
    except Exception:
        shutil.copy2(backup, nginx_path)
        run(["nginx", "-t"])
        run(["systemctl", "reload", "nginx"])
        raise
    http_check("https://" + DOMAIN + "/api/health", 200)
    http_check("https://" + DOMAIN + "/pilot/game", 200,
               contains=b'src="shared-game.js"')
    print("Pilot staged successfully: https://" + DOMAIN + "/pilot/game")
    print("Old prestol and prestol-api services were not restarted. "
          "Pilot DB is a dated snapshot, not live-synchronized.")


if __name__ == "__main__":
    try:
        install()
    except Exception as exc:
        # Print only our explicit, sanitized readiness failures.
        # Subprocess/DB failures may include a URL/token; never stringify them.
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print("Pilot staging stopped:", message, file=sys.stderr)
        sys.exit(1)
