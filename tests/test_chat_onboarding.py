"""Chat-first registration and linking: no silent account creation on entry."""
import os
import unittest

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy import func, select

from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity  # noqa: F401
from database.models.platform_identity import PlayerAccount, PlatformIdentity
from services.chat_onboarding import (
    entry_state, create_from_chat, issue_link_from_chat,
    preview_link_from_chat, confirm_link_from_chat, complete_staged_link_from_chat,
    stage_link_from_chat, confirm_staged_link_from_chat,
    cancel_staged_link_from_chat, approve_link_from_source,
    owner_requests, reject_owner_request, profile_from_chat,
    begin_registration, waiting_for_registration_name, propose_registration,
    confirm_registration, cancel_registration, normalize_character_name,
)
from services.platform_accounts import AccountConflict


async def link_two_way(db, token, target_platform, target_id, source_platform, source_id):
    """Never create a target identity until BOTH authenticated chats approve."""
    preview = await stage_link_from_chat(db, token, target_platform, target_id)
    waiting = await confirm_staged_link_from_chat(db, target_platform, target_id, preview.request_ref)
    assert waiting.status == "awaiting_owner"
    return await approve_link_from_source(db, source_platform, source_id, target_id, preview.request_ref)


class ChatOnboardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_start_is_read_only_until_explicit_create(self):
        for platform, identity in (("telegram", 101), ("vk", 201)):
            async with self.sessions() as db:
                status = await entry_state(db, platform, identity)
                self.assertEqual(status.status, "new")
                self.assertEqual((await db.execute(
                    select(func.count()).select_from(PlayerAccount)
                )).scalar_one(), 0)
                self.assertEqual((await db.execute(
                    select(func.count()).select_from(user.User)
                )).scalar_one(), 0)

    async def test_create_is_idempotent_for_both_platforms(self):
        async with self.sessions() as db, db.begin():
            first = await create_from_chat(db, "vk", 201)
            second = await create_from_chat(db, "vk", 201)
            self.assertEqual(first, second)
            self.assertEqual(first.status, "ready")
            self.assertIsNotNone(first.account_id)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 1)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(army.UserArmy)
            )).scalar_one(), 1)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(base.UserBase)
            )).scalar_one(), 1)

    async def test_telegram_legacy_restores_original_balance(self):
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=123, full_name="Старый король",
                             gold_coins=7200, diamonds=11))
            await db.flush()
            original = await entry_state(db, "telegram", 123)
            self.assertEqual(original.status, "legacy")
            result = await create_from_chat(db, "telegram", 123)
            self.assertEqual(result.status, "ready")
            self.assertEqual(result.name, "Старый король")
            self.assertEqual((await db.get(user.User, 123)).gold_coins, 7200)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 1)

    async def test_vk_to_telegram_then_same_account_in_both(self):
        async with self.sessions() as db, db.begin():
            source = await create_from_chat(db, "vk", 201)
            code, target = await issue_link_from_chat(db, "vk", 201)
            self.assertEqual(target, "telegram")
            self.assertEqual(len(code), 43)
            self.assertEqual((await entry_state(db, "telegram", 101)).status, "new")
            preview = await preview_link_from_chat(db, code, "telegram", 101)
            self.assertEqual(preview.account_id, source.account_id)
            self.assertEqual((await entry_state(db, "telegram", 101)).status, "new")
            final = await link_two_way(db, code, "telegram", 101, "vk", 201)
            self.assertEqual(final.account_id, source.account_id)
            self.assertEqual((await entry_state(db, "telegram", 101)).status, "ready")
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 1)
            with self.assertRaisesRegex(ValueError, "Invalid or expired"):
                await preview_link_from_chat(db, code, "telegram", 102)

    async def test_telegram_to_vk_shared_progress(self):
        async with self.sessions() as db, db.begin():
            source = await create_from_chat(db, "telegram", 101)
            original = await db.get(user.User, 101)
            original.gold_coins = 9001
            code, target = await issue_link_from_chat(db, "telegram", 101)
            self.assertEqual(target, "vk")
            final = await link_two_way(db, code, "vk", 201, "telegram", 101)
            self.assertEqual(final.account_id, source.account_id)
            self.assertEqual((await entry_state(db, "vk", 201)).status, "ready")
            self.assertEqual((await db.get(user.User, 101)).gold_coins, 9001)

    async def test_existing_two_characters_never_merge_automatically(self):
        async with self.sessions() as db, db.begin():
            left = await create_from_chat(db, "telegram", 101)
            right = await create_from_chat(db, "vk", 201)
            code, target = await issue_link_from_chat(db, "telegram", 101)
            self.assertEqual(target, "vk")
            with self.assertRaises(AccountConflict):
                await preview_link_from_chat(db, code, "vk", 201)
            self.assertNotEqual(left.account_id, right.account_id)
            self.assertEqual((await entry_state(db, "vk", 201)).account_id, right.account_id)

    async def test_wrong_target_platform_never_consumes_token(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "vk", 201)
            code, target = await issue_link_from_chat(db, "vk", 201)
            self.assertEqual(target, "telegram")
            with self.assertRaises(ValueError):
                await preview_link_from_chat(db, code, "vk", 301)
            self.assertEqual(
                (await preview_link_from_chat(db, code, "telegram", 101)).status,
                "ready",
            )

    async def test_unrecognized_source_cannot_issue_code(self):
        async with self.sessions() as db, db.begin():
            with self.assertRaises(ValueError):
                await issue_link_from_chat(db, "vk", 201)

    async def test_old_vk_user_recovers_without_overwriting(self):
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=-201, gold_coins=9000))
            await db.flush()
            self.assertEqual((await entry_state(db, "vk", 201)).status, "legacy")
            restored = await create_from_chat(db, "vk", 201)
            self.assertEqual(restored.status, "ready")
            self.assertEqual((await db.get(user.User, -201)).gold_coins, 9000)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 1)

    async def test_one_confirmation_links_vk_character_into_telegram_and_preserves_gold(self):
        async with self.sessions() as db, db.begin():
            origin = await create_from_chat(db, "vk", 501)
            player = await db.get(user.User, -501)
            player.gold_coins = 7321
            token, target = await issue_link_from_chat(db, "vk", 501)
            self.assertEqual(target, "telegram")
        async with self.sessions() as db, db.begin():
            pending = await stage_link_from_chat(db, token, "telegram", 601)
            self.assertEqual((await entry_state(db, "telegram", 601)).status, "new")
            linked = await complete_staged_link_from_chat(
                db, "telegram", 601, pending.request_ref)
            self.assertEqual(linked.account_id, origin.account_id)
            self.assertEqual(linked.status, "ready")
        async with self.sessions() as db:
            profile_vk = await profile_from_chat(db, "vk", 501)
            profile_tg = await profile_from_chat(db, "telegram", 601)
            self.assertEqual(profile_vk, profile_tg)
            self.assertEqual(profile_tg.gold, 7321)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User))).scalar_one(), 1)
        async with self.sessions() as db, db.begin():
            with self.assertRaises(ValueError):
                await complete_staged_link_from_chat(db, "telegram", 601, pending.request_ref)

    async def test_one_confirmation_links_telegram_character_into_vk_and_preserves_army(self):
        async with self.sessions() as db, db.begin():
            origin = await create_from_chat(db, "telegram", 601)
            token, target = await issue_link_from_chat(db, "telegram", 601)
            self.assertEqual(target, "vk")
            preview = await stage_link_from_chat(db, token, "vk", 501)
            linked = await complete_staged_link_from_chat(db, "vk", 501, preview.request_ref)
            self.assertEqual(linked.account_id, origin.account_id)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "ready")
        async with self.sessions() as db:
            self.assertEqual(await profile_from_chat(db, "telegram", 601),
                             await profile_from_chat(db, "vk", 501))
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User))).scalar_one(), 1)

    async def test_one_confirmation_fails_closed_on_wrong_ref_expiry_or_second_hero(self):
        from datetime import timedelta
        from services.platform_accounts import digest, now_utc
        from database.models.platform_identity import LinkChallenge
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 601)
            token, _ = await issue_link_from_chat(db, "telegram", 601)
            pending = await stage_link_from_chat(db, token, "vk", 501)
            with self.assertRaises(ValueError):
                await complete_staged_link_from_chat(db, "vk", 501, "0" * 24)
            # Another authenticated VK account cannot claim this identity.
            with self.assertRaises(ValueError):
                await complete_staged_link_from_chat(db, "vk", 502, pending.request_ref)
            challenge = await db.get(LinkChallenge, digest(token))
            challenge.expires_at = now_utc() - timedelta(seconds=1)
            await db.flush()
            with self.assertRaises(ValueError):
                await complete_staged_link_from_chat(db, "vk", 501, pending.request_ref)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "new")
        async with self.sessions() as db, db.begin():
            new_token, _ = await issue_link_from_chat(db, "telegram", 601)
            staged = await stage_link_from_chat(db, new_token, "vk", 501)
            await create_from_chat(db, "vk", 501)
            with self.assertRaises(AccountConflict):
                await complete_staged_link_from_chat(db, "vk", 501, staged.request_ref)

    async def test_vkontakte_first_chat_confirmation_in_telegram(self):
        async with self.sessions() as db, db.begin():
            vk = await create_from_chat(db, "vk", 501)
            token, target = await issue_link_from_chat(db, "vk", 501)
            self.assertEqual(target, "telegram")
            preview = await stage_link_from_chat(db, token, "telegram", 601)
            self.assertEqual(preview.account_id, vk.account_id)
            self.assertEqual((await entry_state(db, "telegram", 601)).status, "new")
            waiting = await confirm_staged_link_from_chat(db, "telegram", 601, preview.request_ref)
            self.assertEqual(waiting.status, "awaiting_owner")
            self.assertEqual((await entry_state(db, "telegram", 601)).status, "new")
            self.assertIn((601, preview.request_ref), await owner_requests(db, "vk", 501))
            confirmed = await approve_link_from_source(db, "vk", 501, 601, preview.request_ref)
            self.assertEqual(confirmed.account_id, vk.account_id)
            self.assertEqual((await entry_state(db, "vk", 501)).account_id, vk.account_id)
            self.assertEqual((await entry_state(db, "telegram", 601)).account_id, vk.account_id)
            with self.assertRaises(ValueError):
                await confirm_staged_link_from_chat(db, "telegram", 601, preview.request_ref)

    async def test_telegram_first_chat_confirmation_in_vk(self):
        async with self.sessions() as db, db.begin():
            tg = await create_from_chat(db, "telegram", 601)
            token, target = await issue_link_from_chat(db, "telegram", 601)
            self.assertEqual(target, "vk")
            preview = await stage_link_from_chat(db, token, "vk", 501)
            self.assertEqual(preview.account_id, tg.account_id)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "new")
            waiting = await confirm_staged_link_from_chat(db, "vk", 501, preview.request_ref)
            self.assertEqual(waiting.status, "awaiting_owner")
            confirmed = await approve_link_from_source(db, "telegram", 601, 501, preview.request_ref)
            self.assertEqual(confirmed.account_id, tg.account_id)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "ready")

    async def test_cancel_and_expiration_do_not_change_account(self):
        from datetime import timedelta
        from services.platform_accounts import digest, now_utc
        from database.models.platform_identity import LinkChallenge
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 601)
            token, _ = await issue_link_from_chat(db, "telegram", 601)
            pending = await stage_link_from_chat(db, token, "vk", 501)
            await cancel_staged_link_from_chat(db, "vk", 501, pending.request_ref)
            with self.assertRaises(ValueError):
                await confirm_staged_link_from_chat(db, "vk", 501, pending.request_ref)
            pending = await stage_link_from_chat(db, token, "vk", 501)
            challenge = await db.get(LinkChallenge, digest(token))
            challenge.expires_at = now_utc() - timedelta(seconds=1)
            await db.flush()
            with self.assertRaises(ValueError):
                await confirm_staged_link_from_chat(db, "vk", 501, pending.request_ref)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "new")

    async def test_conflict_created_between_preview_and_confirmation(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 601)
            token, _ = await issue_link_from_chat(db, "telegram", 601)
            pending = await stage_link_from_chat(db, token, "vk", 501)
            await confirm_staged_link_from_chat(db, "vk", 501, pending.request_ref)
            created = await create_from_chat(db, "vk", 501)
            with self.assertRaises(AccountConflict):
                await approve_link_from_source(db, "telegram", 601, 501, pending.request_ref)
            self.assertEqual(
                (await entry_state(db, "vk", 501)).account_id,
                created.account_id,
            )

    async def test_restored_incomplete_identity_created_only_on_button(self):
        from services.platform_accounts import resolve_account
        async with self.sessions() as db, db.begin():
            account = await resolve_account(db, "vk", 501)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "incomplete")
            self.assertEqual((await db.execute(
                select(func.count()).select_from(user.User)
            )).scalar_one(), 0)
            restored = await create_from_chat(db, "vk", 501)
            self.assertEqual(restored.account_id, account.id)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "ready")

    async def test_no_direct_one_click_link_and_wrong_owner_denied(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 101)
            await create_from_chat(db, "telegram", 102)
            code, _ = await issue_link_from_chat(db, "telegram", 101)
            with self.assertRaisesRegex(ValueError, "Source owner approval"):
                await confirm_link_from_chat(db, code, "vk", 201)
            pending = await stage_link_from_chat(db, code, "vk", 201)
            with self.assertRaises(ValueError):
                await confirm_staged_link_from_chat(db, "vk", 201, "wrong-reference")
            with self.assertRaises(ValueError):
                await approve_link_from_source(db, "telegram", 101, 201, pending.request_ref)
            await confirm_staged_link_from_chat(db, "vk", 201, pending.request_ref)
            with self.assertRaises(ValueError):
                await approve_link_from_source(db, "telegram", 102, 201, pending.request_ref)
            self.assertEqual((await entry_state(db, "vk", 201)).status, "new")
            await approve_link_from_source(db, "telegram", 101, 201, pending.request_ref)
            self.assertEqual((await entry_state(db, "vk", 201)).status, "ready")
            with self.assertRaises(ValueError):
                await approve_link_from_source(db, "telegram", 101, 201, pending.request_ref)

    async def test_owner_rejection_and_stale_cancel_do_not_link(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "vk", 501)
            code1, _ = await issue_link_from_chat(db, "vk", 501)
            first = await stage_link_from_chat(db, code1, "telegram", 601)
            code2, _ = await issue_link_from_chat(db, "vk", 501)
            second = await stage_link_from_chat(db, code2, "telegram", 601)
            with self.assertRaises(ValueError):
                await cancel_staged_link_from_chat(db, "telegram", 601, first.request_ref)
            with self.assertRaises(ValueError):
                await confirm_staged_link_from_chat(db, "telegram", 601, first.request_ref)
            await confirm_staged_link_from_chat(db, "telegram", 601, second.request_ref)
            await reject_owner_request(db, "vk", 501, 601, second.request_ref)
            self.assertEqual((await entry_state(db, "telegram", 601)).status, "new")
            self.assertEqual(await owner_requests(db, "vk", 501), [])
            with self.assertRaises(ValueError):
                await approve_link_from_source(db, "vk", 501, 601, second.request_ref)

    async def test_profile_is_identical_after_link_and_does_not_modify_progress(self):
        async with self.sessions() as db, db.begin():
            await create_from_chat(db, "telegram", 777)
            player = await db.get(user.User, 777)
            player.gold_coins = 8725
            before = await profile_from_chat(db, "telegram", 777)
            self.assertEqual((before.gold, before.telegram_connected, before.vk_connected),
                             (8725, True, False))
            code, _ = await issue_link_from_chat(db, "telegram", 777)
            await link_two_way(db, code, "vk", 888, "telegram", 777)
            after_tg = await profile_from_chat(db, "telegram", 777)
            after_vk = await profile_from_chat(db, "vk", 888)
            self.assertEqual(after_tg, after_vk)
            self.assertEqual((after_vk.gold, after_vk.troops, after_vk.castle_level),
                             (8725, 15, 1))
            self.assertTrue(after_vk.telegram_connected and after_vk.vk_connected)

    async def test_named_registration_explicitly_requires_two_actions(self):
        async with self.sessions() as db, db.begin():
            ref = await begin_registration(db, "telegram", 13001)
            self.assertTrue(await waiting_for_registration_name(db, "telegram", 13001))
            self.assertEqual((await entry_state(db, "telegram", 13001)).status, "new")
            staged = await propose_registration(db, "telegram", 13001, "Князь   Артур")
            self.assertEqual(staged.name, "Князь Артур")
            self.assertNotEqual(staged.request_ref, ref)
            self.assertFalse(await waiting_for_registration_name(db, "telegram", 13001))
            self.assertEqual((await db.execute(select(func.count()).select_from(user.User))).scalar_one(), 0)
            self.assertEqual((await db.execute(select(func.count()).select_from(PlayerAccount))).scalar_one(), 0)
            with self.assertRaises(ValueError):
                await confirm_registration(db, "telegram", 13001, ref)
            with self.assertRaises(ValueError):
                await confirm_registration(db, "telegram", 13002, staged.request_ref)
            ready = await confirm_registration(db, "telegram", 13001, staged.request_ref)
            self.assertEqual((ready.status, ready.name), ("ready", "Князь Артур"))
            self.assertEqual((await entry_state(db, "telegram", 13001)).account_id, ready.account_id)
            self.assertEqual((await db.execute(select(func.count()).select_from(user.User))).scalar_one(), 1)
            self.assertEqual((await db.execute(select(func.count()).select_from(army.UserArmy))).scalar_one(), 1)
            self.assertEqual((await db.execute(select(func.count()).select_from(base.UserBase))).scalar_one(), 1)
            with self.assertRaises(ValueError):
                await confirm_registration(db, "telegram", 13001, staged.request_ref)

    async def test_registration_expiry_cancel_stale_ref_and_conflicting_character(self):
        from datetime import timedelta
        from services.platform_accounts import now_utc
        from database.models.platform_identity import RegistrationDraft
        async with self.sessions() as db, db.begin():
            first = await propose_registration(db, "vk", 501, "Первый")
            second = await propose_registration(db, "vk", 501, "Второй")
            with self.assertRaises(ValueError):
                await cancel_registration(db, "vk", 501, first.request_ref)
            with self.assertRaises(ValueError):
                await confirm_registration(db, "vk", 501, first.request_ref)
            draft = await db.get(RegistrationDraft, ("vk", 501))
            draft.expires_at = now_utc() - timedelta(seconds=1)
            await db.flush()
            with self.assertRaises(ValueError):
                await confirm_registration(db, "vk", 501, second.request_ref)
            self.assertEqual((await entry_state(db, "vk", 501)).status, "new")
            fresh = await propose_registration(db, "vk", 501, "Третий")
            await cancel_registration(db, "vk", 501, fresh.request_ref)
            self.assertEqual((await db.execute(select(func.count()).select_from(user.User))).scalar_one(), 0)
            await create_from_chat(db, "vk", 501)
            with self.assertRaises(ValueError):
                await propose_registration(db, "vk", 501, "Четвёртый")

    async def test_name_validation_and_legacy_restoration_never_rename(self):
        for name in ("<script>", "X", "   ", "9" * 30, "12345", "Пётр!"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                normalize_character_name(name)
        self.assertEqual(normalize_character_name("  князь   Иван-2 "), "князь Иван-2")
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=-404, full_name="Старинный герой", gold_coins=98765))
            await db.flush()
            with self.assertRaises(ValueError):
                await propose_registration(db, "vk", 404, "Подмена")
            restored = await create_from_chat(db, "vk", 404)
            self.assertEqual(restored.name, "Старинный герой")
            self.assertEqual((await db.get(user.User, -404)).gold_coins, 98765)

    async def test_vk_and_telegram_named_starters_do_not_share_without_linking(self):
        async with self.sessions() as db, db.begin():
            tg = await propose_registration(db, "telegram", 202, "Московский князь")
            vk = await propose_registration(db, "vk", 202, "Французский король")
            first = await confirm_registration(db, "telegram", 202, tg.request_ref)
            second = await confirm_registration(db, "vk", 202, vk.request_ref)
            self.assertNotEqual(first.account_id, second.account_id)
            self.assertEqual((await db.get(user.User, 202)).full_name, "Московский князь")
            self.assertEqual((await db.get(user.User, -202)).full_name, "Французский король")
            self.assertEqual((await db.execute(select(func.count()).select_from(user.User))).scalar_one(), 2)
