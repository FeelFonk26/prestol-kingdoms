"""Landing in a bot must not steal an identity from a VK-first player."""
import os
os.environ.setdefault("BOT_TOKEN", "test-token")
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, patch, MagicMock

from aiogram.types import Message, User as TelegramUser, Chat
from core.config import settings
from handlers.start import cmd_start, cmd_help
from handlers.onboarding import keyboard, welcome, notify_vk_owner, HasUnconfirmedRegistration, receive_registration_name
from services.chat_onboarding import EntryState
from middlewares import auth_check


def message(text):
    return Message(
        message_id=1, date=datetime.utcnow(), text=text,
        chat=Chat(id=123, type="private"),
        from_user=TelegramUser(id=123, is_bot=False, first_name="Игрок"),
    )


class TelegramOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_launch_commands_do_not_create_player(self):
        for command in ("/start", "/start payload", "/help"):
            with self.subTest(command=command):
                event = message(command)
                callback = AsyncMock(return_value="handled")
                with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
                     patch.object(auth_check, "AsyncSessionLocal") as sessions:
                    data = {}
                    result = await auth_check.AuthAndDatabaseMiddleware()(callback, event, data)
                    self.assertEqual(result, "handled")
                    self.assertIsNone(data["current_user"])
                    sessions.assert_not_called()
                    callback.assert_awaited_once()

    async def test_start_renders_registration_choices_without_character(self):
        event = message("/start")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal") as sessions, \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("new")
            await cmd_start(event, None)
        answer.assert_awaited_once()
        self.assertIn("ПРЕСТОЛ", answer.await_args.args[0])
        buttons = answer.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(buttons[0][0].callback_data, "onb:create")
        self.assertEqual(buttons[1][0].callback_data, "onb:existing")
        self.assertFalse(any(b.web_app for row in buttons for b in row))
        lookup.assert_awaited_once()

    async def test_existing_player_goes_straight_to_game(self):
        event = message("/start")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal"), \
             patch("handlers.onboarding.entry_state", new_callable=AsyncMock) as lookup, \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            lookup.return_value = EntryState("ready", "Воин", "account-1")
            await cmd_start(event, None)
        self.assertIn("С возвращением", answer.await_args.args[0])
        markup = answer.await_args.kwargs["reply_markup"]
        self.assertFalse(markup.is_persistent)
        self.assertTrue(markup.one_time_keyboard)
        self.assertEqual(markup.keyboard[0][0].text, "🎮 Играть")
        self.assertIsNone(markup.keyboard[0][0].web_app)
        # The text button sends an inline Mini App launch with signed identity.
        self.assertIn("👤 Профиль", [
            item.text for row in markup.keyboard for item in row
        ])
        self.assertIn("🔗 Привязка", [
            item.text for row in markup.keyboard for item in row
        ])
        self.assertEqual([len(row) for row in markup.keyboard], [1, 3, 3, 3, 1])
        self.assertEqual(markup.keyboard[-1][0].text, "🏠 Главное меню")

    async def test_help_requires_no_existing_character(self):
        event = message("/help")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            await cmd_help(event)
        answer.assert_awaited_once()
        self.assertIn("ПРЕСТОЛ", answer.await_args.args[0])

    async def test_disabled_platform_mode_uses_existing_legacy_user_path(self):
        event = message("/start")
        callback = AsyncMock(return_value="handled")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", False), \
             patch.object(auth_check, "AsyncSessionLocal") as sessions, \
             patch.object(auth_check, "get_or_create_user", new_callable=AsyncMock) as legacy, \
             patch.object(auth_check, "entry_state", new_callable=AsyncMock) as shared:
            legacy.return_value = object()
            result = await auth_check.AuthAndDatabaseMiddleware()(callback, event, {})
            self.assertEqual(result, "handled")
            self.assertEqual(legacy.await_count, 1)
            self.assertEqual(legacy.await_args.kwargs["telegram_id"], 123)
            shared.assert_not_awaited()
            sessions.assert_called_once()


class TelegramRegistrationMiddlewareRegressionTests(unittest.IsolatedAsyncioTestCase):
    """Reproduces real /start -> create -> name after a clean-world reset."""

    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from core.database import Base
        from database.models import user, base, army, market, battle, group, platform_identity
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_unregistered_name_reaches_handler_only_with_open_draft(self):
        from services.chat_onboarding import begin_registration, confirm_registration, entry_state
        from handlers.onboarding import receive_registration_name
        from sqlalchemy import select
        from database.models.user import User
        from middlewares.auth_check import AuthAndDatabaseMiddleware
        event = message("FeelFonk")
        gate = AuthAndDatabaseMiddleware()
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(auth_check, "AsyncSessionLocal", self.sessions), \
             patch("handlers.onboarding.AsyncSessionLocal", self.sessions), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            forwarded = AsyncMock(return_value="forwarded")
            # Before /start/create: no new user and no text accepted.
            result = await gate(forwarded, event, {})
            self.assertIsNone(result)
            forwarded.assert_not_awaited()
            self.assertIn("Для начала", answer.await_args.args[0])
            answer.reset_mock()

            # Simulate the exact draft started by the "Создать персонажа" button.
            async with self.sessions() as db, db.begin():
                draft_ref = await begin_registration(db, "telegram", 123)
            self.assertEqual(len(draft_ref), 24)
            async def deliver(message_event, data):
                self.assertIsNone(data["current_user"])
                await receive_registration_name(message_event)
                return "name accepted"
            result = await gate(deliver, event, {})
            self.assertEqual(result, "name accepted")
            self.assertIn("FeelFonk", answer.await_args.args[0])
            buttons = answer.await_args.kwargs["reply_markup"].inline_keyboard
            confirmation = buttons[0][0].callback_data.split(":")[-1]
            self.assertEqual(len(confirmation), 24)
            async with self.sessions() as db:
                self.assertEqual((await entry_state(db,"telegram",123)).status,"new")
                self.assertIsNone(await db.get(User,123))
            async with self.sessions() as db, db.begin():
                done = await confirm_registration(db,"telegram",123,confirmation)
            self.assertEqual((done.status, done.name), ("ready","FeelFonk"))

    async def test_vkontakte_first_link_code_not_blocked_by_telegram_gate(self):
        from middlewares.auth_check import AuthAndDatabaseMiddleware
        code = "A" * 43
        forwarded = AsyncMock(return_value="link handler")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(auth_check, "AsyncSessionLocal", self.sessions):
            data = {}
            result = await AuthAndDatabaseMiddleware()(forwarded, message(code), data)
            self.assertEqual(result, "link handler")
            self.assertIsNone(data["current_user"])
            forwarded.assert_awaited_once()

    async def test_unregistered_gameplay_action_is_still_blocked(self):
        from middlewares.auth_check import AuthAndDatabaseMiddleware
        forwarded = AsyncMock(return_value="unexpected")
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(auth_check, "AsyncSessionLocal", self.sessions), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            result = await AuthAndDatabaseMiddleware()(forwarded, message("/daily"), {})
            self.assertIsNone(result)
            forwarded.assert_not_awaited()
            answer.assert_awaited_once()


class TelegramOneConfirmationLinkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from core.database import Base
        from database.models import user, base, army, market, battle, group, platform_identity
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_vkontakte_to_telegram_one_confirmation_creates_ready_menu(self):
        from services.chat_onboarding import (
            create_from_chat, issue_link_from_chat, stage_link_from_chat,
            entry_state, profile_from_chat,
        )
        from handlers import onboarding
        async with self.sessions() as db, db.begin():
            origin = await create_from_chat(db, "vk", 501)
            token, target = await issue_link_from_chat(db, "vk", 501)
            self.assertEqual(target, "telegram")
            pending = await stage_link_from_chat(db, token, "telegram", 123)
        call = MagicMock()
        call.message.chat.type = "private"
        call.from_user.id = 123
        call.data = "onb:confirm:" + pending.request_ref
        call.answer = AsyncMock()
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal", self.sessions), \
             patch("handlers.onboarding._present_ready", new_callable=AsyncMock) as present, \
             patch("handlers.onboarding.notify_vk_linked", new_callable=AsyncMock) as notify:
            await onboarding.onboarding_callback(call)
            present.assert_awaited_once()
            self.assertIn("связаны", present.await_args.args[2])
            self.assertEqual(present.await_args.args[1].status, "ready")
            notify.assert_awaited_once()
            self.assertEqual(notify.await_args.args[0], 501)
        async with self.sessions() as db:
            linked = await entry_state(db, "telegram", 123)
            self.assertEqual(linked.account_id, origin.account_id)
            self.assertEqual(linked.status, "ready")
            self.assertEqual(await profile_from_chat(db, "vk", 501),
                             await profile_from_chat(db, "telegram", 123))

class TelegramBottomKeyboardEconomyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from core.database import Base
        from database.models import user, base, army, market, battle, group, platform_identity
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        from services.chat_onboarding import create_from_chat
        from database.models.user import User
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 123)
            player = await db.get(User, 123)
            player.diamonds = 400
            player.raid_horns = 2

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_vip_and_horns_bottom_menu_only_offer_explicit_confirmation(self):
        from handlers import onboarding
        from keyboards.platform_reply import TG_VIP, TG_HORNS
        from database.models.user import User
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal", self.sessions), \
             patch.object(Message, "answer", new_callable=AsyncMock) as answer:
            for label, expected in ((TG_VIP, "onb:vip:7d"), (TG_HORNS, "onb:horn")):
                answer.reset_mock()
                await onboarding.shared_menu_message(message(label))
                answer.assert_awaited_once()
                buttons = answer.await_args.kwargs["reply_markup"].inline_keyboard
                self.assertIn(expected, [btn.callback_data for row in buttons for btn in row])
            async with self.sessions() as db:
                player = await db.get(User, 123)
                self.assertEqual((player.diamonds, player.raid_horns), (400, 2))

    async def test_purchase_confirmation_is_idempotent_per_message_and_action(self):
        from handlers import onboarding
        from database.models.user import User
        call = MagicMock()
        call.message.chat.type = "private"
        call.message.message_id = 900
        call.from_user.id = 123
        call.data = "onb:vip:7d"
        call.answer = AsyncMock()
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal", self.sessions), \
             patch("handlers.onboarding._reply", new_callable=AsyncMock) as reply:
            await onboarding.onboarding_callback(call)
            self.assertIn("Алмазы: 100", reply.await_args.args[1])
            await onboarding.onboarding_callback(call)
            async with self.sessions() as db:
                player = await db.get(User, 123)
                self.assertEqual(player.diamonds, 100)
                self.assertTrue(player.is_vip)
            call.data = "onb:horn"
            call.message.message_id = 901
            await onboarding.onboarding_callback(call)
            await onboarding.onboarding_callback(call)
            async with self.sessions() as db:
                player = await db.get(User, 123)
                self.assertEqual((player.diamonds, player.raid_horns), (97, 3))

class SourceApprovalNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_target_notifies_vk_owner_with_verified_buttons(self):
        session = MagicMock()
        session.__aenter__ = AsyncMock(return_value=object())
        session.__aexit__ = AsyncMock(return_value=None)
        with patch.object(settings, "VK_COMMUNITY_TOKEN", "test-token"), \
             patch("handlers.onboarding.aiohttp.ClientSession", return_value=session), \
             patch("handlers.onboarding.vk_call", new_callable=AsyncMock) as send:
            await notify_vk_owner(12345, 67890, "Мой Герой", "f" * 24)
        send.assert_awaited_once()
        payload = send.await_args.kwargs
        self.assertEqual(payload["peer_id"], 12345)
        self.assertIn("Мой Герой", payload["message"])
        self.assertIn("\n", payload["message"])
        self.assertNotIn("67890", payload["message"])
        import json
        buttons = json.loads(payload["keyboard"])["buttons"]
        self.assertEqual(len(buttons[0]), 2)
        approve = json.loads(buttons[0][0]["action"]["payload"])
        reject = json.loads(buttons[0][1]["action"]["payload"])
        self.assertEqual((approve["target"], approve["ref"]), (67890, "f" * 24))
        self.assertEqual((approve["link_action"], reject["link_action"]), ("allow", "deny"))


class TelegramNamedRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from core.database import Base
        from database.models import user, base, army, market, battle, group, platform_identity
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_name_text_is_accepted_only_after_explicit_button(self):
        from services.chat_onboarding import begin_registration, confirm_registration, entry_state
        lookup = HasUnconfirmedRegistration()
        with patch.object(settings, "ENABLE_PLATFORM_AUTH", True), \
             patch("handlers.onboarding.AsyncSessionLocal", self.sessions):
            self.assertFalse(await lookup(message("Князь Дмитрий")))
            async with self.sessions() as db, db.begin():
                ref = await begin_registration(db, "telegram", 123)
            self.assertTrue(await lookup(message("Князь Дмитрий")))
            with patch.object(Message, "answer", new_callable=AsyncMock) as answer:
                await receive_registration_name(message("Князь Дмитрий"))
            markup = answer.await_args.kwargs["reply_markup"].inline_keyboard
            confirm = markup[0][0].callback_data.split(":")[-1]
            self.assertNotEqual(confirm, ref)
            async with self.sessions() as db:
                self.assertEqual((await entry_state(db, "telegram", 123)).status, "new")
            self.assertFalse(await lookup(message("Другое имя")))
            async with self.sessions() as db, db.begin():
                result = await confirm_registration(db, "telegram", 123, confirm)
            self.assertEqual((result.status, result.name), ("ready", "Князь Дмитрий"))
            self.assertFalse(await lookup(message("Незваный текст")))
