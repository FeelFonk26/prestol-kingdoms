from typing import Callable, Dict, Any, Awaitable
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Message, CallbackQuery
from core.database import AsyncSessionLocal
from core.config import settings
from database.crud.user_crud import get_user, get_or_create_user
from services.platform_accounts import resolve_account, ensure_character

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

        if settings.ENABLE_PLATFORM_AUTH and isinstance(event, Message):
            # Private /start and /help are launch surfaces, not registration.
            # Especially important for VK-first players opening the Telegram bot
            # to link an existing character: an extra TG character would conflict.
            words = (event.text or "").split()
            command = words[0].split("@", 1)[0].lower() if words else ""
            verify = command == "/start" and len(words) > 1 and words[1] == "verify"
            if event.chat.type == "private" and command in ("/start", "/help") and not verify:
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
                    async with session.begin():
                        account = await resolve_account(session, "telegram", from_user.id)
                        key = await ensure_character(session, account, "telegram", from_user.id)
                        user = await get_user(session, key)
                        user.username = from_user.username
                        user.full_name = from_user.full_name or "Воин"
                data["session"] = session
                data["current_user"] = user
                
                return await handler(event, data)
            except Exception:
                await session.rollback()
                raise
