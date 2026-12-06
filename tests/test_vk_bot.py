"""VK onboarding should never spam, echo messages, or create player records."""
import json
import unittest
from unittest.mock import AsyncMock, patch, MagicMock

from services import vk_bot
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services.chat_onboarding import (
    create_from_chat, issue_link_from_chat, stage_link_from_chat,
    confirm_staged_link_from_chat, approve_link_from_source, entry_state,
)


class VKBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_private_explicit_entry_commands(self):
        for message in (
            {"from_id": 123, "peer_id": 123, "text": "ordinary chat"},
            {"from_id": 123, "peer_id": 123, "text": ""},
            {"from_id": 123, "peer_id": 456, "text": "Начать"},
            {"from_id": 123, "peer_id": 123, "out": 1, "text": "Начать"},
            {"from_id": -123, "peer_id": -123, "text": "Начать"},
            {"from_id": "123", "peer_id": 123, "text": "Начать"},
        ):
            with self.subTest(message=message):
                with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
                    await vk_bot.handle_message(None, message)
                    call.assert_not_awaited()

    async def test_welcome_has_app_link_and_stable_deduplication(self):
        message = {"from_id": 123, "peer_id": 123, "id": 789,
                   "text": "Начать"}
        with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
            await vk_bot.handle_message(None, message)
            await vk_bot.handle_message(None, message)
            self.assertEqual(call.await_count, 2)
            args = call.await_args_list
            self.assertEqual(args[0].args[1], "messages.send")
            self.assertEqual(args[0].kwargs["random_id"], args[1].kwargs["random_id"])
            keyboard = json.loads(args[0].kwargs["keyboard"])
            self.assertEqual(keyboard["buttons"][0][0]["action"]["link"],
                             f"https://vk.com/app{vk_bot.settings.VK_APP_ID}")
            self.assertEqual(args[0].kwargs["peer_id"], 123)
            self.assertEqual(vk_bot.reply_random_id(123, message),
                             vk_bot.reply_random_id(123, message))
            self.assertNotEqual(vk_bot.reply_random_id(123, message),
                                vk_bot.reply_random_id(123, {**message, "id": 790}))

    async def test_supported_commands(self):
        for command in ("/start", "start", "начать", "играть", "меню", "/help"):
            with self.subTest(command=command):
                with patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as call:
                    await vk_bot.handle_message(None, {
                        "from_id": 123, "peer_id": 123, "text": command})
                    call.assert_awaited_once()


class VKKeyboardTransportTests(unittest.IsolatedAsyncioTestCase):
    def test_vk_link_button_has_no_unsupported_color(self):
        action = vk_bot._url_button("🎮 Играть", "https://vk.com/app123", color="positive")
        self.assertEqual(action["action"]["type"], "open_link")
        self.assertNotIn("color", action)

    async def test_invalid_keyboard_recovers_with_minimal_menu(self):
        event = {"id": 777, "peer_id": 123, "from_id": 123, "text": "Начать"}
        raw = vk_bot._menu(vk_bot.EntryState("ready", "Князь"))[1]
        async def call(_http, method, **kwargs):
            self.assertEqual(method, "messages.send")
            if "Основное меню обновляется" not in kwargs["message"]:
                raise vk_bot.VKAPIError(method, 911)
            self.assertEqual(json.loads(kwargs["keyboard"])["buttons"][0][0]["action"]["label"],
                             vk_bot.VK_MENU)
            return 100
        with patch.object(vk_bot, "vk_call", new=AsyncMock(side_effect=call)) as invoke:
            await vk_bot._send_vk(None, 123, event, "Главное меню", raw)
            self.assertEqual(invoke.await_count, 2)

    async def test_other_vk_errors_raise_only_numeric_code(self):
        event = {"id": 777, "peer_id": 123, "from_id": 123, "text": "Начать"}
        with patch.object(vk_bot, "vk_call",
                          new=AsyncMock(side_effect=vk_bot.VKAPIError("messages.send", 901))) as invoke:
            with self.assertRaises(vk_bot.VKAPIError) as failure:
                await vk_bot._send_vk(None, 123, event, "test", "{}")
            self.assertEqual(failure.exception.code, 901)
            self.assertNotIn("token", str(failure.exception).lower())
            invoke.assert_awaited_once()


class VKChatFirstTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(
            self.engine, expire_on_commit=False, autoflush=False
        )

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def action(self, label, identifier=123, event_id=10, ref=None, payload=None):
        event = {"from_id": identifier, "peer_id": identifier,
                 "id": event_id, "text": label}
        if ref is not None:
            event["ref"] = ref
        if payload is not None:
            event["payload"] = json.dumps(payload)
        with patch.object(vk_bot.settings, "ENABLE_PLATFORM_AUTH", True), \
             patch.object(vk_bot, "AsyncSessionLocal", self.sessions), \
             patch.object(vk_bot, "vk_call", new_callable=AsyncMock) as send:
            await vk_bot.handle_message(None, event)
            if send.await_count:
                return send.await_args.kwargs
        return None

    async def create_named(self, name="Князь Владимир", identifier=123):
        prompt = await self.action(vk_bot.VK_CREATE, identifier=identifier)
        self.assertIn("Как назовём", prompt["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", identifier)).status, "new")
        preview = await self.action(name, identifier=identifier, event_id=21)
        self.assertIn(name, preview["message"])
        button = json.loads(preview["keyboard"])["buttons"][0][0]["action"]
        confirmed = await self.action(button["label"], identifier=identifier, event_id=22,
                                      payload=json.loads(button["payload"]))
        self.assertIn("Герой создан", confirmed["message"])
        return confirmed

    async def test_vk_start_has_two_choices_and_creates_nothing(self):
        response = await self.action("Начать")
        self.assertIn("ПРЕСТОЛ", response["message"])
        buttons = json.loads(response["keyboard"])["buttons"]
        self.assertEqual(buttons[0][0]["action"]["label"], vk_bot.VK_CREATE)
        self.assertEqual(buttons[1][0]["action"]["label"], vk_bot.VK_EXISTING)
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "new")
        self.assertIsNone(await self.action("Как-то другое сообщение"))


    async def test_vk_main_keyboard_has_castle_and_army_like_telegram(self):
        await self.create_named()
        home = await self.action("Начать", event_id=410)
        markup = json.loads(home["keyboard"])
        self.assertFalse(markup["inline"])
        labels = [item["action"]["label"] for row in markup["buttons"] for item in row]
        for label in (vk_bot.VK_PROFILE, vk_bot.VK_CASTLE, vk_bot.VK_ARMY,
                      vk_bot.VK_DAILY, vk_bot.VK_MARKET, vk_bot.VK_TOP):
            self.assertIn(label, labels)

    async def test_vk_castle_and_army_use_the_same_unchanged_character(self):
        await self.create_named("Князь Владимир")
        castle = await self.action(vk_bot.VK_CASTLE, event_id=411)
        self.assertIn("Замок Князь Владимир", castle["message"])
        self.assertIn("уровень 1", castle["message"])
        self.assertIn("1,000", castle["message"])
        army = await self.action(vk_bot.VK_ARMY, event_id=412)
        self.assertIn("Армия Князь Владимир", army["message"])
        self.assertIn("15", army["message"])
        async with self.sessions() as db:
            from database.models.user import User
            from database.models.army import UserArmy
            from database.models.base import UserBase
            player = await db.get(User, -123)
            army = await db.get(UserArmy, -123)
            castle = await db.get(UserBase, -123)
            self.assertEqual(player.gold_coins, 1000)
            self.assertEqual(army.infantry_count, 10)
            self.assertEqual(castle.hq_level, 1)

    async def test_vk_castle_without_character_stays_locked(self):
        denied = await self.action(vk_bot.VK_CASTLE, event_id=413)
        self.assertIn("Действие не выполнено", denied["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "new")

    async def test_vk_market_menu_read_only_and_sqlite_trades_fail_closed(self):
        await self.create_named()
        home = await self.action("Начать", event_id=801)
        buttons = json.loads(home["keyboard"])["buttons"]
        labels = [item["action"]["label"] for row in buttons for item in row]
        self.assertIn(vk_bot.VK_MARKET, labels)
        market_menu = await self.action(vk_bot.VK_MARKET, event_id=802)
        self.assertIn("Рынок королевств", market_menu["message"])
        denied = await self.action("/sell SHIELD 40 GOLD", event_id=803)
        self.assertIn("PostgreSQL", denied["message"])
        async with self.sessions() as db:
            self.assertEqual((await db.execute(
                __import__("sqlalchemy").select(market.MarketItem)
            )).scalars().all(), [])

    async def test_vk_leaderboard_matches_canonical_telegram_character(self):
        await self.create_named()
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 999)
            player = await db.get(user.User, 999)
            player.full_name = "Другой герой"
            player.gold_coins = 99999
        menu = await self.action(vk_bot.VK_TOP, event_id=901)
        self.assertIn("Рейтинг королевств", menu["message"])
        strongest = await self.action(vk_bot.VK_TOP_GOLD, event_id=902)
        self.assertIn("Другой герой", strongest["message"])
        self.assertIn("99,999", strongest["message"])
        self.assertNotIn("telegram_id", strongest["message"])
        self.assertNotIn("999:", strongest["message"])

    async def test_vk_daily_reward_and_vip_share_receipt_economy(self):
        await self.create_named()
        first = await self.action(vk_bot.VK_DAILY, event_id=301)
        self.assertIn("Золото: 1,500", first["message"])
        same = await self.action(vk_bot.VK_DAILY, event_id=301)
        self.assertIn("Золото: 1,500", same["message"])
        next_day = await self.action(vk_bot.VK_DAILY, event_id=302)
        self.assertIn("Золото: 1,500", next_day["message"])
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, -123)
            self.assertEqual(player.gold_coins, 1500)
            player.diamonds = 450
        menu = await self.action(vk_bot.VK_VIP, event_id=303)
        buttons = json.loads(menu["keyboard"])["buttons"]
        chosen = json.loads(buttons[1][0]["action"]["payload"])
        self.assertEqual(chosen, {"game_action":"buy_vip","plan_key":"7d"})
        result = await self.action(buttons[1][0]["action"]["label"], event_id=304,
                                   payload=chosen)
        self.assertIn("Алмазы: 150", result["message"])
        repeat = await self.action(buttons[1][0]["action"]["label"], event_id=304,
                                   payload=chosen)
        self.assertIn("Алмазы: 150", repeat["message"])
        async with self.sessions() as db:
            player = await db.get(user.User, -123)
            self.assertEqual(player.diamonds, 150)
            self.assertTrue(player.is_vip)

    async def test_vk_horn_recharge_has_confirmation_and_no_repeat_charge(self):
        await self.create_named()
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, -123)
            player.raid_horns = 2
            player.diamonds = 10
        menu = await self.action(vk_bot.VK_RECHARGE, event_id=405)
        self.assertIn("за 3 игровых алмаза", menu["message"])
        button = json.loads(menu["keyboard"])["buttons"][0][0]["action"]
        payload = json.loads(button["payload"])
        first = await self.action(button["label"], event_id=406, payload=payload)
        self.assertIn("Алмазы: 7", first["message"])
        second = await self.action(button["label"], event_id=406, payload=payload)
        self.assertIn("Алмазы: 7", second["message"])
        async with self.sessions() as db:
            player = await db.get(user.User, -123)
            self.assertEqual((player.diamonds, player.raid_horns), (7, 3))
        with self.assertRaises(ValueError):
            vk_bot.verified_vk_action_id(123, {})
        with self.assertRaises(ValueError):
            vk_bot.verified_vk_action_id(123, {"id": True})

    async def test_vk_profile_shows_linked_status_and_is_read_only(self):
        await self.create_named()
        response = await self.action(vk_bot.VK_PROFILE, event_id=11)
        self.assertIn("Профиль", response["message"])
        self.assertIn("Золото", response["message"])
        self.assertIn("ВКонтакте ✅", response["message"])
        self.assertIn("Telegram ❌", response["message"])
        self.assertFalse(json.loads(response["keyboard"])["inline"])
        for label in (vk_bot.VK_CASTLE, vk_bot.VK_ARMY):
            info = await self.action(label, event_id=300 if label == vk_bot.VK_CASTLE else 301)
            self.assertFalse(json.loads(info["keyboard"])["inline"])
            self.assertNotIn("Продолжить игру", info["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "ready")

    async def test_vk_create_then_link_to_telegram_without_second_hero(self):
        await self.create_named()
        menu = await self.action("Начать", event_id=11)
        self.assertIn("С возвращением", menu["message"])
        response = await self.action(vk_bot.VK_LINK_TG, event_id=12)
        buttons = json.loads(response["keyboard"])["buttons"]
        link = buttons[0][0]["action"]["link"]
        self.assertTrue(link.startswith("https://t.me/" + vk_bot.settings.BOT_USERNAME
                                        + "?start=bind_"))
        token = link.split("bind_", 1)[1]
        self.assertEqual(len(token), 43)
        async with self.sessions() as db, db.begin():
            vk = await entry_state(db, "vk", 123)
            pending = await stage_link_from_chat(db, token, "telegram", 234)
            await confirm_staged_link_from_chat(db, "telegram", 234, pending.request_ref)
            self.assertEqual((await entry_state(db, "telegram", 234)).status, "new")
        requests = await self.action("Запросы привязки", event_id=13)
        request_button = json.loads(requests["keyboard"])["buttons"][0][0]["action"]
        approval = await self.action(request_button["label"], event_id=14,
                                     payload=json.loads(request_button["payload"]))
        self.assertIn("Аккаунты связаны", approval["message"])
        async with self.sessions() as db:
            tg = await entry_state(db, "telegram", 234)
            self.assertEqual(vk.account_id, tg.account_id)

    async def test_vk_name_cancellation_and_stale_buttons_never_create_character(self):
        prompt = await self.action(vk_bot.VK_CREATE)
        first = json.loads(prompt["keyboard"])["buttons"][0][0]["action"]
        preview = await self.action("Король Иван", event_id=31)
        confirm = json.loads(preview["keyboard"])["buttons"][0][0]["action"]
        # Reopening name entry invalidates the previous confirmation.
        await self.action(vk_bot.VK_CREATE, event_id=32)
        stale = await self.action(confirm["label"], event_id=33,
                                  payload=json.loads(confirm["payload"]))
        self.assertIn("Действие не выполнено", stale["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "new")
        # The old cancel button must not cancel the new draft.
        denied = await self.action(first["label"], event_id=34,
                                   payload=json.loads(first["payload"]))
        self.assertIn("Действие не выполнено", denied["message"])
        typed = await self.action("Князь Святослав", event_id=35)
        self.assertIn("Князь Святослав", typed["message"])

    async def test_telegram_hero_code_confirmed_in_vk(self):
        async with self.sessions() as db, db.begin():
            src = await create_from_chat(db, "telegram", 234)
            token, target = await issue_link_from_chat(db, "telegram", 234)
            self.assertEqual(target, "vk")
        self.assertIn("Уже играешь", (await self.action(vk_bot.VK_EXISTING))["message"])
        staged = await self.action(token, event_id=12)
        self.assertIn("Персонаж найден", staged["message"])
        action = json.loads(staged["keyboard"])["buttons"][0][0]["action"]
        done = await self.action(action["label"], event_id=13,
                                 payload=json.loads(action["payload"]))
        self.assertIn("Telegram и ВКонтакте связаны", done["message"])
        self.assertIn("С возвращением", done["message"])
        self.assertFalse(json.loads(done["keyboard"])["inline"])
        async with self.sessions() as db:
            vk = await entry_state(db, "vk", 123)
            self.assertEqual(vk.status, "ready")
            self.assertEqual(vk.account_id, src.account_id)
        menu = await self.action(vk_bot.VK_MENU, event_id=14)
        self.assertIn("С возвращением", menu["message"])

    async def test_target_confirm_finalizes_link_on_first_try_and_prevents_replay(self):
        async with self.sessions() as db, db.begin():
            source = await create_from_chat(db, "telegram", 234)
            token, _ = await issue_link_from_chat(db, "telegram", 234)
        preview = await self.action(token, event_id=410)
        button = json.loads(preview["keyboard"])["buttons"][0][0]["action"]
        payload = json.loads(button["payload"])
        confirmed = await self.action(button["label"], event_id=411, payload=payload)
        self.assertIn("С возвращением", confirmed["message"])
        self.assertFalse(json.loads(confirmed["keyboard"])["inline"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).account_id,
                             source.account_id)
        # Reusing a stale UI button cannot mint a second account.
        rejected = await self.action(button["label"], event_id=412, payload=payload)
        self.assertIn("Действие не выполнено", rejected["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).account_id,
                             source.account_id)

    async def test_vk_code_confirmation_does_not_replace_existing_character(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 234)
            await create_from_chat(db, "vk", 123)
            token, _ = await issue_link_from_chat(db, "telegram", 234)
        failed = await self.action(token)
        self.assertIn("два персонажа", failed["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "ready")

    async def test_vkontakte_ref_link_stages_tg_hero_only_after_start(self):
        async with self.sessions() as db, db.begin():
            source = await create_from_chat(db, "telegram", 441)
            token, target = await issue_link_from_chat(db, "telegram", 441)
            self.assertEqual(target, "vk")
        pending = await self.action("Начать", event_id=55, ref="bind_" + token)
        self.assertIn("Персонаж найден", pending["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "new")
        action = json.loads(pending["keyboard"])["buttons"][0][0]["action"]
        confirmation = await self.action(action["label"], event_id=56,
                                         payload=json.loads(action["payload"]))
        self.assertIn("Telegram и ВКонтакте связаны", confirmation["message"])
        async with self.sessions() as db:
            linked = await entry_state(db, "vk", 123)
            self.assertEqual(linked.status, "ready")
            self.assertEqual(linked.account_id, source.account_id)

    async def test_malformed_ref_does_not_link_or_create_hero(self):
        reply = await self.action("Начать", event_id=70, ref="bind_not-a-real-code")
        self.assertIn("Как начнём?", reply["message"])
        async with self.sessions() as db:
            self.assertEqual((await entry_state(db, "vk", 123)).status, "new")


class OwnerNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_vk_target_sends_telegram_owner_one_click_approve_and_deny(self):
        response = MagicMock()
        response.raise_for_status = MagicMock()
        response.json = AsyncMock(return_value={"ok": True})
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=response)
        context.__aexit__ = AsyncMock(return_value=None)
        http = MagicMock()
        http.post.return_value = context
        await vk_bot.notify_telegram_owner(http, 67890, 12345, "Князь Никита", "a" * 24)
        http.post.assert_called_once()
        url = http.post.call_args.args[0]
        self.assertIn("sendMessage", url)
        payload = http.post.call_args.kwargs["json"]
        self.assertEqual(payload["chat_id"], 67890)
        self.assertIn("Князь Никита", payload["text"])
        self.assertNotIn("12345", payload["text"])
        buttons = payload["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(len(buttons), 2)
        self.assertEqual(buttons[0]["callback_data"], "onb:allow:12345:" + "a" * 24)
        self.assertEqual(buttons[1]["callback_data"], "onb:deny:12345:" + "a" * 24)
