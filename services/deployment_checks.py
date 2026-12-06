"""Startup guardrails for production platform-auth rollout."""
from urllib.parse import urlsplit
from uuid import UUID
from sqlalchemy import select
from database.models.platform_identity import SharedWorldBinding


def validate_deployment(settings):
    if not settings.ENABLE_PLATFORM_AUTH:
        return
    if not settings.DATABASE_URL.startswith("postgresql+asyncpg://"):
        raise RuntimeError("Shared-platform gameplay requires PostgreSQL for transaction locking")
    bot_only = getattr(settings, "BOT_ONLY", False)
    if bot_only and getattr(settings, "API_ONLY", False):
        raise RuntimeError("API_ONLY and BOT_ONLY are mutually exclusive")
    if bot_only:
        if settings.PORT != 0:
            raise RuntimeError("BOT_ONLY must not expose a second HTTP listener")
    elif not 0 < settings.PORT < 65536:
        raise RuntimeError("PORT is required when shared platform API is enabled")
    url = urlsplit(settings.MINI_APP_URL)
    if url.scheme != "https" or not url.hostname or url.path not in ("/game", "/pilot/game"):
        raise RuntimeError("MINI_APP_URL must be the public HTTPS address ending in /game")
    if settings.API_BIND_HOST not in ("127.0.0.1", "::1"):
        raise RuntimeError("Shared-platform API must bind to loopback behind the HTTPS proxy")
    if not settings.VK_APP_ID or not settings.VK_APP_SECRET:
        raise RuntimeError("VK_APP_ID and VK_APP_SECRET are required for VK Mini App login")
    if not getattr(settings, "API_ONLY", False) and (not settings.VK_COMMUNITY_TOKEN or not settings.VK_GROUP_ID):
        raise RuntimeError("VK community token and group ID are required for the dual-platform bot")
    if getattr(settings, "ENVIRONMENT", "development").lower() == "production" or bot_only:
        supplied = getattr(settings, "EXPECTED_WORLD_ID", "")
        try:
            if str(UUID(supplied)) != supplied:
                raise ValueError("Invalid UUID format")
        except (ValueError, AttributeError, TypeError):
            raise RuntimeError("Production shared-platform services require EXPECTED_WORLD_ID")



async def validate_world_connection(session_factory, expected_world_id: str):
    """Fail startup closed unless the connected PostgreSQL is the approved world.

    Two URLs that only *look* alike do not imply the same DB. Both production
    workers must query the same randomly stamped world before serving traffic.
    """
    try:
        if str(UUID(expected_world_id)) != expected_world_id:
            raise ValueError("Invalid world ID")
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError("World ID missing or malformed")
    async with session_factory() as db:
        if db.get_bind().dialect.name != "postgresql":
            raise RuntimeError("The shared world is not PostgreSQL")
        binding = (await db.execute(
            select(SharedWorldBinding).where(SharedWorldBinding.key == "primary")
        )).scalar_one_or_none()
        if binding is None or binding.world_id != expected_world_id:
            raise RuntimeError("Connected PostgreSQL does NOT match the approved world")
        return binding.world_id


async def validate_world_schema(session_factory):
    """Read-only, strict production schema guard before any API/bot startup.

    A migration must install all expected ORM tables and columns up front.
    Never silently create empty user data tables during boot.
    """
    from sqlalchemy import inspect
    from core.database import Base
    from database.models import user, base, army, market, battle, group, platform_identity  # noqa: F401
    async with session_factory() as db:
        connection = await db.connection()
        def check(sync_connection):
            inspector = inspect(sync_connection)
            present = set(inspector.get_table_names())
            required = set(Base.metadata.tables)
            missing = required - present
            if missing:
                raise RuntimeError(
                    "Production world is missing migrated tables: "
                    + ", ".join(sorted(missing))
                )
            for name, table in Base.metadata.tables.items():
                columns = {col["name"] for col in inspector.get_columns(name)}
                expected = set(table.columns.keys())
                if not expected.issubset(columns):
                    raise RuntimeError(
                        "Production world missing columns in " + name + ": "
                        + ", ".join(sorted(expected - columns))
                    )
        await connection.run_sync(check)
