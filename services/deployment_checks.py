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
    if url.scheme != "https" or not url.hostname or url.path != "/game":
        raise RuntimeError("MINI_APP_URL must be the public HTTPS address ending in /game")
    if bool(settings.VK_COMMUNITY_TOKEN) != bool(settings.VK_GROUP_ID):
        raise RuntimeError("VK_COMMUNITY_TOKEN and VK_GROUP_ID must be configured together")
