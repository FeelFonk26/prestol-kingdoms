"""Startup guardrails for production platform-auth rollout."""
from urllib.parse import urlsplit


def validate_deployment(settings):
    if not settings.ENABLE_PLATFORM_AUTH:
        return
    if not settings.DATABASE_URL.startswith("postgresql+asyncpg://"):
        raise RuntimeError("Shared-platform gameplay requires PostgreSQL for transaction locking")
    if not 0 < settings.PORT < 65536:
        raise RuntimeError("PORT is required when shared platform auth is enabled")
    url = urlsplit(settings.MINI_APP_URL)
    if url.scheme != "https" or not url.hostname or url.path not in ("/game", "/pilot/game"):
        raise RuntimeError("MINI_APP_URL must be the public HTTPS address ending in /game")
    if settings.API_BIND_HOST not in ("127.0.0.1", "::1"):
        raise RuntimeError("Shared-platform API must bind to loopback behind the HTTPS proxy")
    if not settings.VK_APP_ID or not settings.VK_APP_SECRET:
        raise RuntimeError("VK_APP_ID and VK_APP_SECRET are required for VK Mini App login")
    if not getattr(settings, "API_ONLY", False) and (not settings.VK_COMMUNITY_TOKEN or not settings.VK_GROUP_ID):
        raise RuntimeError("VK community token and group ID are required for the dual-platform bot")
