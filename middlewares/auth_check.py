from typing import Callable, Dict, Any, Awaitable
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery
from core.database import AsyncSessionLocal
from core.config import settings
from database.crud.user_crud import get_user, get_or_create_user
from services.chat_onboarding import entry_state
from database.models.platform_identity import PlayerAccount

class AuthAndDatabaseMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any]
    ) -> Any:
        from_user = None
        if isinstance(event, Message) and event.from_user:
            from_user = event.from_user
        elif isinstance(event, CallbackQuery) and event.from_user:
            from_user = event.from_user

        if not from_user or from_user.is_bot:
            return await handler(event, data)

        if settings.ENABLE_PLATFORM_AUTH:
            if isinstance(event, CallbackQuery) and (event.data or "").startswith("onb:"):
                # Onboarding callbacks must run before any implicit character creation.
                data["current_user"] = None
                return await handler(event, data)
            if isinstance(event, Message) and event.chat.type == "private":
                words = (event.text or "").split()
                command = words[0].split("@", 1)[0].lower() if words else ""
                if command in ("/start", "/help"):
                    data["current_user"] = None
                    return await handler(event, data)

        async with AsyncSessionLocal() as session:
            try:
                if not settings.ENABLE_PLATFORM_AUTH:
                    # Preserve the unmodified legacy middleware contract until
                    # the shared-platform rollout is explicitly enabled.
                    user = await get_or_create_user(
                        session=session,
                        telegram_id=from_user.id,
                        username=from_user.username,
                        full_name=from_user.full_name or "Warrior",
                    )
                else:
                    # No other Telegram action may register a new user implicitly.
                    # A new or legacy player must enter via /start first.
                    status = await entry_state(session, "telegram", from_user.id)
                    if status.status != "ready":
                        if isinstance(event, CallbackQuery):
                            await event.answer("Сначала открой /start в личке бота.", show_alert=True)
                        elif isinstance(event, Message):
                            await event.answer("👑 Для начала открой /start в личке @PrestolKingdomsBot.")
                        return None
                    account = await session.get(PlayerAccount, status.account_id)
                    user = await get_user(session, account.legacy_telegram_id)
                    if user is None:
                        raise ValueError("Platform identity has no character")
                data["session"] = session
                data["current_user"] = user
                
                return await handler(event, data)
            except Exception:
                await session.rollback()
                raise
