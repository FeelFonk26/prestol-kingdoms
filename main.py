import os
import asyncio
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo

from core.config import settings
from core.logger import logger
from core.database import init_db
from middlewares.rate_limit import ThrottlingMiddleware
from middlewares.auth_check import AuthAndDatabaseMiddleware
from handlers import register_all_routers

async def start_render_health_server() -> web.AppRunner | None:
    if settings.ENABLE_PLATFORM_AUTH and settings.BOT_ONLY:
        return None
    port_str = settings.PORT
    if not port_str:
        if settings.ENABLE_PLATFORM_AUTH:
            raise RuntimeError('PORT is required when platform authentication is enabled')
        return

    try:
        port = int(port_str)
        async def handle_ping(request):
            return web.Response(text="PRESTOL API online")

        async def legacy_api_health(request):
            # Keep the existing /api/health contract when the old API is retired.
            return web.json_response({"status": "ok", "service": "prestol-api"},
                                     headers={"Cache-Control": "no-store",
                                              "X-Prestol-Platform": "shared"})

        app = web.Application(client_max_size=32768)
        if settings.ENABLE_PLATFORM_AUTH:
            from services.auth_api import register_auth_routes
            register_auth_routes(app)
            from services.game_web import register_game_routes
            register_game_routes(app)
        app.router.add_get("/", handle_ping)
        app.router.add_get("/health", handle_ping)
        app.router.add_get("/api/health", legacy_api_health)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, settings.API_BIND_HOST if settings.ENABLE_PLATFORM_AUTH else "0.0.0.0", port)
        await site.start()
        logger.info(f"Prestol API listening on port {port}")
        return runner
    except Exception as e:
        if "runner" in locals():
            await runner.cleanup()
        if settings.ENABLE_PLATFORM_AUTH:
            raise
        logger.warning(f"Could not bind to Render PORT: {e}")

async def set_default_commands(bot: Bot) -> None:
    if settings.ENABLE_PLATFORM_AUTH:
        await bot.set_my_commands([
            BotCommand(command="start", description="👑 Открыть ПРЕСТОЛ"),
            BotCommand(command="help", description="📜 Как играть"),
            BotCommand(command="profile", description="👤 Мой персонаж"),
            BotCommand(command="base", description="🏰 Крепость"),
            BotCommand(command="army", description="⚔️ Армия"),
            BotCommand(command="market", description="🏪 Рынок игроков"),
            BotCommand(command="daily", description="🎁 Ежедневная награда"),
            BotCommand(command="top", description="🏆 Рейтинг королевств"),
            BotCommand(command="vip", description="👑 Привилегии VIP"),
        ])
        return
    commands = [
        BotCommand(command="start", description="🏰 Open Main Dashboard"),
        BotCommand(command="profile", description="👤 View Empire Profile & Treasury"),
        BotCommand(command="base", description="🏛️ Inspect Fortress & Defense"),
        BotCommand(command="army", description="⚔️ Military Barracks & Troops"),
        BotCommand(command="attack", description="🏴‍☠️ Launch PvP Raid on a Base"),
        BotCommand(command="shield", description="🛡️ Activate Divine Peace Shield"),
        BotCommand(command="daily", description="🎁 Claim Daily Gold & Diamonds"),
        BotCommand(command="market", description="🏪 Open P2P Marketplace"),
        BotCommand(command="top", description="🏆 View Global Leaderboards"),
        BotCommand(command="vip", description="👑 Piko VIP Membership Perks"),
        BotCommand(command="help", description="📜 View Guide & Commands"),
    ]
    await bot.set_my_commands(commands)

async def main() -> None:
    logger.info("Starting PikoBot initialization...")

    from services.deployment_checks import validate_deployment
    validate_deployment(settings)

    # Production must NEVER call create_all() against an unverified world:
    # an accidental wrong DSN could otherwise create tables in the wrong DB.
    live_world = settings.ENABLE_PLATFORM_AUTH and (
        settings.ENVIRONMENT.lower() == "production" or settings.BOT_ONLY
    )
    if live_world:
        from core.database import AsyncSessionLocal
        from services.deployment_checks import (
            validate_world_connection, validate_world_schema
        )
        await validate_world_connection(AsyncSessionLocal, settings.EXPECTED_WORLD_ID)
        # A missing game table is an incomplete cutover, not a reason to
        # quietly generate empty wallets or armies in production.
        await validate_world_schema(AsyncSessionLocal)
    else:
        # Only an isolated development or API-only pilot may create tables.
        await init_db()

    # Bind API routes before exposing a Mini App button in Telegram.
    # A missing port or static file must never leave the bot pointing at a dead UI.
    api_runner = await start_render_health_server()
    if settings.API_ONLY:
        # Run separately from the already deployed Telegram and VK bot services.
        # This process must NEVER call getUpdates or VK Long Poll.
        logger.info("Prestol pilot API-only mode started (no bot polling)")
        try:
            await asyncio.Event().wait()
        finally:
            if api_runner is not None:
                await api_runner.cleanup()
        return

    # 2. Setup Bot & Dispatcher
    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN)
    )
    dp = Dispatcher()

    # 3. Register Middlewares
    dp.message.outer_middleware(ThrottlingMiddleware(rate_limit=0.8))
    dp.callback_query.outer_middleware(ThrottlingMiddleware(rate_limit=0.5))

    dp.message.middleware(AuthAndDatabaseMiddleware())
    dp.callback_query.middleware(AuthAndDatabaseMiddleware())

    # 4. Register Feature Routers
    register_all_routers(dp)

    # 5. Set Telegram UI Commands & WebApp Menu Button
    try:
        await set_default_commands(bot)
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                type="web_app",
                text="👑 Играть",
                web_app=WebAppInfo(url=settings.MINI_APP_URL)
            )
        )
        bot_user = await bot.get_me()
        logger.info(f"Bot connected successfully as @{bot_user.username} (ID: {bot_user.id})")
        logger.info(f"Telegram Mini App configured at: {settings.MINI_APP_URL}")
    except Exception as e:
        logger.error(f"Failed to fetch bot info or set commands: {e}")

    # 6. Start Shield Expiration Background Notifier (6h, 2h, 30m, 5m DM alerts)
    from services.shield_notifier import run_shield_expiration_monitor
    asyncio.create_task(run_shield_expiration_monitor(bot))

    logger.info("Prestol bot is active and polling updates...")
    from services.vk_bot import run_vk_bot
    vk_task = asyncio.create_task(run_vk_bot())
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        vk_task.cancel()
        await asyncio.gather(vk_task, return_exceptions=True)
        if api_runner is not None:
            await api_runner.cleanup()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("PikoBot stopped cleanly.")
