import os
import unittest
from uuid import uuid4
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from core.database import Base
from database.models import user, base, army, market, battle, group, platform_identity
from services.platform_accounts import resolve_account
from services.gameplay_actions import execute_action

class GameplayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=123, gold_coins=1000,
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            self.account = (await resolve_account(db, "telegram", 123)).id

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_training_and_replay(self):
        body = {"request_id": str(uuid4()), "action": "train_troops", "troop_type": "infantry", "amount": 5}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertEqual(first["gold"], 900)
            self.assertEqual(first["troops"], 20)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), first)
            with self.assertRaises(ValueError):
                await execute_action(db, self.account, dict(body, amount=6))
            self.assertEqual((await db.get(user.User, 123)).gold_coins, 900)

    async def test_insufficient_funds(self):
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, {"request_id": str(uuid4()), "action": "upgrade_hq"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["gold"], 1000)

    async def test_invalid_quantity(self):
        async with self.sessions() as db, db.begin():
            for amount in (True, -1, 0, 1001, 1.5):
                with self.assertRaises(ValueError):
                    await execute_action(db, self.account, {"request_id": str(uuid4()), "action": "train_troops", "troop_type": "infantry", "amount": amount})

    async def test_daily_reward_once_for_both_duplicate_and_new_requests(self):
        first_action = {"request_id": str(uuid4()), "action": "claim_daily"}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, first_action)
            self.assertTrue(first["ok"])
            self.assertEqual(first["gold"], 1500)
            diamonds = first["diamonds"]
        async with self.sessions() as db, db.begin():
            replay = await execute_action(db, self.account, first_action)
            self.assertEqual(replay, first)
            another = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "claim_daily"})
            self.assertFalse(another["ok"])
            self.assertEqual(another["gold"], 1500)
            self.assertEqual(another["diamonds"], diamonds)

    async def test_second_day_after_24_hours_awards_once_and_advances_streak(self):
        from datetime import datetime, timedelta
        first_request = {"request_id": str(uuid4()), "action": "claim_daily"}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, first_request)
            self.assertTrue(first["ok"])
            self.assertEqual((first["streak_day"], first["next_streak_day"]), (1, 2))
            self.assertEqual((first["gold"], first["diamonds"]), (1500, 25))
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, 123)
            player.daily_claimed_at = datetime.utcnow() - timedelta(hours=25)
        day_two_request = {"request_id": str(uuid4()), "action": "claim_daily"}
        async with self.sessions() as db, db.begin():
            second = await execute_action(db, self.account, day_two_request)
            self.assertTrue(second["ok"])
            self.assertEqual((second["streak_day"], second["next_streak_day"]), (2, 3))
            self.assertEqual((second["gold"], second["diamonds"]), (2500, 27))
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, day_two_request), second)
            denied = await execute_action(db, self.account,
                {"request_id": str(uuid4()), "action": "claim_daily"})
            self.assertFalse(denied["ok"])
            self.assertEqual((denied["gold"], denied["diamonds"]), (2500, 27))
            self.assertEqual(denied["next_streak_day"], 3)

    async def test_seventh_day_streak_awards_royal_shield_and_resets(self):
        from datetime import datetime, timedelta
        from database.models.platform_identity import DailyStreakState
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, 123)
            player.daily_claimed_at = datetime.utcnow() - timedelta(hours=25)
            db.add(DailyStreakState(account_id=self.account, next_day=7))
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "claim_daily"})
            self.assertTrue(result["ok"])
            self.assertEqual(result["streak_day"], 7)
            self.assertEqual(result["next_streak_day"], 1)
            self.assertEqual(result["gold"], 51000)
            self.assertEqual(result["diamonds"], 75)
            from sqlalchemy import select
            from database.models.base import UserBase
            shield = (await db.execute(select(UserBase.shield_until).where(UserBase.user_id == 123))).scalar_one()
            self.assertGreater(shield, datetime.utcnow() + timedelta(hours=11))

    async def test_streak_resets_after_missed_day(self):
        from datetime import datetime, timedelta
        from database.models.platform_identity import DailyStreakState
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, 123)
            player.daily_claimed_at = datetime.utcnow() - timedelta(hours=50)
            db.add(DailyStreakState(account_id=self.account, next_day=5))
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "claim_daily"})
            self.assertTrue(result["ok"])
            self.assertEqual(result["streak_day"], 1)
            self.assertEqual(result["next_streak_day"], 2)
            self.assertEqual(result["gold"], 1500)

    async def test_wheel_free_spin_is_once_per_day_and_replay_safe(self):
        from unittest.mock import patch
        body = {"request_id": str(uuid4()), "action": "spin_wheel", "paid": False}
        async with self.sessions() as db, db.begin():
            with patch("services.gameplay_actions.secrets.randbelow", return_value=0):
                first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertEqual(first["prize_index"], 0)
            self.assertEqual(first["gold"], 2000)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), first)
            second = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "spin_wheel", "paid": False})
            self.assertFalse(second["ok"])
            self.assertEqual(second["gold"], 2000)

    async def test_wheel_paid_spin_charges_once_and_awards_correct_troops(self):
        from unittest.mock import patch
        body = {"request_id": str(uuid4()), "action": "spin_wheel", "paid": True}
        async with self.sessions() as db, db.begin():
            with patch("services.gameplay_actions.secrets.randbelow", return_value=2):
                result = await execute_action(db, self.account, body)
            self.assertTrue(result["ok"])
            self.assertEqual(result["prize_index"], 2)
            self.assertEqual(result["troops"], 65)
            self.assertEqual(result["diamonds"], 20)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), result)
            self.assertEqual((await db.get(user.User, 123)).diamonds, 20)

    async def test_wheel_paid_spin_rejects_insufficient_diamonds(self):
        async with self.sessions() as db, db.begin():
            (await db.get(user.User, 123)).diamonds = 0
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "spin_wheel", "paid": True})
            self.assertFalse(result["ok"])
            self.assertEqual(result["diamonds"], 0)

    async def test_wheel_rejects_invalid_paid_flag(self):
        async with self.sessions() as db, db.begin():
            for flag in ("true", 1, None):
                with self.assertRaises(ValueError):
                    await execute_action(db, self.account, {
                        "request_id": str(uuid4()), "action": "spin_wheel", "paid": flag})

    async def test_vip_is_atomic_and_request_identity_protects_membership(self):
        async with self.sessions() as db, db.begin():
            player = await db.get(user.User, 123)
            player.diamonds = 450
        body = {"request_id": str(uuid4()), "action": "buy_vip", "plan_key": "7d"}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertEqual(first["diamonds"], 150)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), first)
            with self.assertRaises(ValueError):
                await execute_action(db, self.account, dict(body, plan_key="2d"))
            player = await db.get(user.User, 123)
            self.assertEqual(player.membership_tier, "VIP")
            self.assertIsNotNone(player.membership_expires_at)
            rejected = await execute_action(db, self.account, {
                "request_id": str(uuid4()), "action": "buy_vip", "plan_key": "28d"})
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["diamonds"], 150)

    async def test_vip_rejects_unrecognized_plans(self):
        for plan in (None, "", "300d", 2, "VIP", True):
            with self.subTest(plan=plan):
                async with self.sessions() as db, db.begin():
                    with self.assertRaises(ValueError):
                        await execute_action(db, self.account, {
                            "request_id": str(uuid4()), "action": "buy_vip",
                            "plan_key": plan})

    async def test_raid_is_atomic_and_replayed_once(self):
        from sqlalchemy import select, func
        from database.models.battle import BattleLog
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=-456, full_name="Защитник", gold_coins=2000,
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            defender = (await resolve_account(db, "vk", 456)).id
        body = {"request_id": str(uuid4()), "action": "raid",
                "target_account_id": defender}
        async with self.sessions() as db, db.begin():
            first = await execute_action(db, self.account, body)
            self.assertTrue(first["ok"])
            self.assertFalse(first["victory"])  # Starting fortress defeats a 15-troop attacker.
            self.assertEqual(first["raid_horns"], 2)
            self.assertEqual(first["defender_account_id"], defender)
            self.assertEqual(first["gold"], 950)
        async with self.sessions() as db, db.begin():
            replay = await execute_action(db, self.account, body)
            self.assertEqual(replay, first)
            self.assertEqual((await db.get(user.User, 123)).gold_coins, 950)
            self.assertEqual((await db.get(user.User, -456)).gold_coins, 2050)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(BattleLog)
            )).scalar_one(), 1)

    async def test_raid_blocks_self_and_changed_replay_target(self):
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=778, full_name="Цель",
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            target = (await resolve_account(db, "telegram", 778)).id
            db.add(user.User(telegram_id=779, full_name="Вторая цель",
                army=army.UserArmy(), base=base.UserBase()))
            await db.flush()
            second_target = (await resolve_account(db, "telegram", 779)).id
        key = str(uuid4())
        async with self.sessions() as db, db.begin():
            for other in (self.account, "not-an-uuid", str(uuid4())):
                with self.assertRaises(ValueError):
                    await execute_action(db, self.account,
                        {"request_id": str(uuid4()), "action": "raid",
                         "target_account_id": other})
            first = await execute_action(db, self.account,
                {"request_id": key, "action": "raid", "target_account_id": target})
            self.assertTrue(first["ok"])
            with self.assertRaisesRegex(ValueError, "Конфликт идентификатора действия"):
                await execute_action(db, self.account,
                    {"request_id": key, "action": "raid",
                     "target_account_id": second_target})

    async def test_shielded_defender_gets_no_loot_or_battle_log(self):
        from datetime import timedelta, datetime
        from sqlalchemy import select, func
        from database.models.battle import BattleLog
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=778, full_name="Мирная крепость",
                army=army.UserArmy(),
                base=base.UserBase(shield_until=datetime.utcnow()+timedelta(hours=1))))
            await db.flush()
            target = (await resolve_account(db, "telegram", 778)).id
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account,
                {"request_id": str(uuid4()), "action": "raid",
                 "target_account_id": target})
            self.assertFalse(result["ok"])
            self.assertEqual(result["raid_horns"], 3)
            self.assertEqual(result["gold"], 1000)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(BattleLog)
            )).scalar_one(), 0)

    async def test_horn_recharge_spends_once_and_replay_is_safe(self):
        async with self.sessions() as db, db.begin():
            hero = await db.get(user.User, 123)
            hero.raid_horns = 2
        body = {"request_id": str(uuid4()), "action": "recharge_horn"}
        async with self.sessions() as db, db.begin():
            result = await execute_action(db, self.account, body)
            self.assertTrue(result["ok"])
            self.assertEqual((result["diamonds"], result["raid_horns"]), (22, 3))
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), result)
            again = await execute_action(db, self.account,
                {"request_id": str(uuid4()), "action": "recharge_horn"})
            self.assertFalse(again["ok"])
            self.assertEqual((again["diamonds"], again["raid_horns"]), (22, 3))

    async def test_passive_raid_horn_regeneration_is_read_only(self):
        from datetime import timedelta, datetime
        from services.battle_engine import peek_raid_horns, get_current_raid_horns
        async with self.sessions() as db, db.begin():
            hero = await db.get(user.User, 123)
            hero.raid_horns = 0
            hero.last_horn_regen = datetime.utcnow() - timedelta(minutes=31)
            await db.flush()
            virtual_horns, remaining = peek_raid_horns(hero)
            self.assertEqual(virtual_horns, 2)
            self.assertGreater(remaining, 0)
            self.assertLessEqual(remaining, 15 * 60)
            self.assertEqual(hero.raid_horns, 0, "GET profile must not write energy")
            actual_horns, _ = get_current_raid_horns(hero)
            self.assertEqual(actual_horns, 2)
            self.assertEqual(hero.raid_horns, 2)

    async def test_victory_moves_not_mints_gold_and_diamonds_once(self):
        from unittest.mock import patch
        from sqlalchemy import select, func
        from database.models.battle import BattleLog
        async with self.sessions() as db, db.begin():
            db.add(user.User(telegram_id=-987, full_name="Побеждённый",
                gold_coins=2000, diamonds=30,
                army=army.UserArmy(infantry_count=0, archer_count=0, siege_count=0),
                base=base.UserBase(defense_power=0, wall_hp=0)))
            await db.flush()
            target = (await resolve_account(db, "vk", 987)).id
        body = {"request_id": str(uuid4()), "action": "raid",
                "target_account_id": target}
        async with self.sessions() as db, db.begin():
            with patch("services.battle_engine.random.uniform", side_effect=[1.0, 1.0, .65, .15]), \
                 patch("services.battle_engine.random.random", return_value=0.0), \
                 patch("services.battle_engine.random.randint", return_value=2):
                result = await execute_action(db, self.account, body)
            self.assertTrue(result["ok"])
            self.assertTrue(result["victory"])
            self.assertEqual((result["loot_gold"], result["loot_diamonds"]), (1300, 2))
            self.assertEqual((result["gold"], result["diamonds"]), (2300, 27))
            self.assertEqual((await db.get(user.User, -987)).gold_coins, 700)
            self.assertEqual((await db.get(user.User, -987)).diamonds, 28)
        async with self.sessions() as db, db.begin():
            self.assertEqual(await execute_action(db, self.account, body), result)
            attacker = await db.get(user.User, 123)
            defender = await db.get(user.User, -987)
            self.assertEqual(attacker.gold_coins + defender.gold_coins, 3000)
            self.assertEqual(attacker.diamonds + defender.diamonds, 55)
            self.assertEqual((await db.execute(
                select(func.count()).select_from(BattleLog)
            )).scalar_one(), 1)
