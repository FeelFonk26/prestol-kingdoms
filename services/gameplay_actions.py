"""Caller owns transaction. PostgreSQL row locking required for concurrent production writes."""
import json
import secrets
from datetime import timedelta
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from database.models.user import User
from database.models.platform_identity import PlayerAccount, GameplayReceipt, FortuneWheelState, DailyStreakState
from database.crud import army_crud, base_crud, user_crud, market_crud
from services.battle_engine import execute_attack, recharge_war_horn
from services.platform_accounts import digest, now_utc

ACTIONS = {
    "upgrade_barracks": army_crud.upgrade_barracks,
    "upgrade_hq": base_crud.upgrade_hq,
    "upgrade_wall": base_crud.upgrade_wall,
    "repair_wall": base_crud.repair_wall,
    "upgrade_turret": base_crud.upgrade_turret,
    "upgrade_mine": base_crud.upgrade_mine,
    "collect_mine": base_crud.collect_mine,
    "activate_shield": base_crud.activate_shield,
    "claim_daily": user_crud.claim_daily_reward,
    "recharge_horn": recharge_war_horn,
}


MARKET_ACTIONS = {
    "market_sell": market_crud.create_market_listing,
    "market_buy": market_crud.buy_market_item,
    "market_cancel": market_crud.cancel_market_listing,
}

async def execute_action(db, account_id, body):
    if not isinstance(body, dict) or not isinstance(body.get("request_id"), str):
        raise ValueError("Некорректный запрос")
    request_id = str(UUID(body["request_id"]))
    action = body.get("action")
    if not isinstance(action, str) or action not in (*ACTIONS, *MARKET_ACTIONS, "train_troops", "buy_vip", "raid", "spin_wheel"):
        raise ValueError("Неизвестное игровое действие")
    args = {}
    if action == "spin_wheel":
        if type(body.get("paid", False)) is not bool:
            raise ValueError("Некорректный режим колеса фортуны")
        args = {"paid": body.get("paid", False)}
    elif action == "train_troops":
        troop, amount = body.get("troop_type"), body.get("amount")
        if not isinstance(troop, str) or troop not in army_crud.TROOP_PRICES or type(amount) is not int or not 1 <= amount <= 1000:
            raise ValueError("Некорректное количество или тип войск")
        args = {"troop_type": troop, "amount": amount}
    elif action == "buy_vip":
        plan = body.get("plan_key")
        if not isinstance(plan, str) or plan not in user_crud.VIP_PLANS:
            raise ValueError("Неизвестный тариф VIP")
        args = {"plan_key": plan}
    elif action == "raid":
        target_id = body.get("target_account_id")
        if not isinstance(target_id, str):
            raise ValueError("Неверный аккаунт противника")
        try:
            target_id = str(UUID(target_id))
        except (TypeError, ValueError):
            raise ValueError("Неверный аккаунт противника")
        if target_id == account_id:
            raise ValueError("Нельзя атаковать собственного героя")
        args = {"target_account_id": target_id}
    elif action == "market_sell":
        item_type, currency, price = (
            body.get("item_type"), body.get("currency"), body.get("price")
        )
        if (type(item_type) is not str or
                item_type not in market_crud.ALLOWED_ITEM_TYPES or
                type(currency) is not str or currency not in ("GOLD", "DIAMOND") or
                type(price) is not int or not 1 <= price <= 1_000_000_000):
            raise ValueError("Некорректное объявление на рынке")
        args = {"item_type": item_type, "currency": currency, "price": price}
    elif action in ("market_buy", "market_cancel"):
        listing_id = body.get("listing_id")
        if type(listing_id) is not int or not 0 < listing_id <= 2_147_483_647:
            raise ValueError("Неверный номер объявления")
        args = {"listing_id": listing_id}
    fingerprint = digest(json.dumps([action, args], sort_keys=True))
    if action == "raid":
        # Lock BOTH account rows in a single stable order before users.
        # Opposing raids A→B and B→A must not form a deadlock cycle,
        # and other game actions share the same account-level serialization.
        all_accounts = (await db.execute(select(PlayerAccount).where(
            PlayerAccount.id.in_([account_id, args["target_account_id"]])
        ).order_by(PlayerAccount.id).with_for_update())).scalars().all()
        by_account = {row.id: row for row in all_accounts}
        account = by_account.get(account_id)
        opponent = by_account.get(args["target_account_id"])
        if account is None or opponent is None or (
                account.legacy_telegram_id is None or opponent.legacy_telegram_id is None):
            raise ValueError("Для набега оба персонажа должны существовать")
        if account.legacy_telegram_id == opponent.legacy_telegram_id:
            raise ValueError("Нельзя атаковать собственный привязанный аккаунт")
    else:
        account = (await db.execute(select(PlayerAccount).where(
            PlayerAccount.id == account_id).with_for_update())).scalar_one_or_none()
        if account is None or account.legacy_telegram_id is None:
            raise ValueError("Персонаж ещё не создан")

    receipt = await db.get(GameplayReceipt, (account_id, request_id))
    if receipt:
        if receipt.payload_hash != fingerprint:
            raise ValueError("Конфликт идентификатора действия")
        return json.loads(receipt.response_json)
    if action == "raid":
        # A single transaction covers loot transfer, both armies/walls,
        # battle log AND the idempotency receipt. Never call battle.commit().
        users = (await db.execute(select(User).where(
            User.telegram_id.in_([account.legacy_telegram_id, opponent.legacy_telegram_id])
        ).order_by(User.telegram_id)
        .options(selectinload(User.army), selectinload(User.base))
        .with_for_update())).scalars().all()
        by_user = {user.telegram_id: user for user in users}
        player = by_user.get(account.legacy_telegram_id)
        defender = by_user.get(opponent.legacy_telegram_id)
        if not player or not defender or not player.army or not player.base or not defender.army or not defender.base:
            raise ValueError("Игровые данные персонажа неполные")
        ok, message, outcome = await execute_attack(
            db, player, defender, commit=False, already_locked=True)
        response = {"ok": ok, "message": message, "gold": player.gold_coins,
                    "diamonds": player.diamonds, "troops": player.army.total_troops,
                    "raid_horns": player.raid_horns,
                    "victory": outcome.is_victory if outcome else None,
                    "loot_gold": outcome.loot_gold if outcome else 0,
                    "loot_diamonds": outcome.loot_diamonds if outcome else 0,
                    "defender_account_id": opponent.id}
    elif action == "claim_daily":
        player = (await db.execute(select(User).where(User.telegram_id == account.legacy_telegram_id)
            .options(selectinload(User.army), selectinload(User.base)).with_for_update())).scalar_one_or_none()
        if player is None or player.army is None or player.base is None:
            raise ValueError("Персонаж не готов")
        streak = await db.get(DailyStreakState, account_id)
        if streak is None:
            streak = DailyStreakState(account_id=account_id, next_day=1)
            db.add(streak)
            await db.flush()
        now = now_utc()
        # A missed day resets the run; a normal claim is available every 24h.
        day = 1 if player.daily_claimed_at and now - player.daily_claimed_at > timedelta(hours=48) else streak.next_day
        result = await user_crud.claim_daily_reward(db, player, commit=False, streak_day=day)
        if result[0]:
            streak.next_day = day % 7 + 1
        response = {"ok": result[0], "message": result[-1],
                    "streak_day": day if result[0] else None,
                    "next_streak_day": streak.next_day,
                    "gold": player.gold_coins, "diamonds": player.diamonds,
                    "troops": player.army.total_troops, "raid_horns": player.raid_horns}
    elif action == "spin_wheel":
        # Account row lock serializes both Telegram and VK requests. The
        # receipt makes retries return the identical prize without minting twice.
        player = (await db.execute(select(User).where(User.telegram_id == account.legacy_telegram_id)
            .options(selectinload(User.army), selectinload(User.base)).with_for_update())).scalar_one_or_none()
        if player is None or player.army is None or player.base is None:
            raise ValueError("Персонаж не готов")
        wheel = await db.get(FortuneWheelState, account_id)
        if wheel is None:
            wheel = FortuneWheelState(account_id=account_id)
            db.add(wheel)
            await db.flush()
        now = now_utc()
        paid = args["paid"]
        if not paid and wheel.last_free_spin_at and now - wheel.last_free_spin_at < timedelta(hours=24):
            response = {"ok": False, "message": "Бесплатное вращение пока недоступно.",
                        "gold": player.gold_coins, "diamonds": player.diamonds,
                        "troops": player.army.total_troops, "raid_horns": player.raid_horns}
        elif paid and player.diamonds < 5:
            response = {"ok": False, "message": "Для дополнительного вращения нужно 5 алмазов.",
                        "gold": player.gold_coins, "diamonds": player.diamonds,
                        "troops": player.army.total_troops, "raid_horns": player.raid_horns}
        else:
            if paid:
                player.diamonds -= 5
            else:
                wheel.last_free_spin_at = now
            index = secrets.randbelow(8)
            prizes = ("1 000 золота", "10 алмазов", "50 пехотинцев",
                      "10 лучников", "5 000 золота", "2 осадных орудия",
                      "25 алмазов", "щит на 12 часов")
            if index == 0: player.gold_coins += 1000
            elif index == 1: player.diamonds += 10
            elif index == 2: player.army.infantry_count += 50
            elif index == 3: player.army.archer_count += 10
            elif index == 4: player.gold_coins += 5000
            elif index == 5: player.army.siege_count += 2
            elif index == 6: player.diamonds += 25
            else:
                expiry = player.base.shield_until
                player.base.shield_until = max(now, expiry) + timedelta(hours=12) if expiry else now + timedelta(hours=12)
            response = {"ok": True, "message": "Колесо фортуны: " + prizes[index],
                        "prize_index": index, "paid": paid,
                        "last_free_spin_at": wheel.last_free_spin_at.isoformat() if wheel.last_free_spin_at else None,
                        "gold": player.gold_coins, "diamonds": player.diamonds,
                        "troops": player.army.total_troops, "raid_horns": player.raid_horns}
    elif action in MARKET_ACTIONS:
        # The CRUD layer locks buyer/seller User rows in ID order before
        # touching listings. Do not pre-lock the buyer here: that could
        # deadlock against an opposite-direction sale.
        player = (await db.execute(select(User).where(
            User.telegram_id == account.legacy_telegram_id
        ).options(selectinload(User.army), selectinload(User.base)))).scalar_one_or_none()
        if player is None or player.army is None or player.base is None:
            raise ValueError("Персонаж не готов")
        result = await MARKET_ACTIONS[action](db, player, **args, commit=False)
        response = {"ok": result[0], "message": result[-1],
                    "gold": player.gold_coins, "diamonds": player.diamonds,
                    "troops": player.army.total_troops, "raid_horns": player.raid_horns}
    else:
        player = (await db.execute(select(User).where(User.telegram_id == account.legacy_telegram_id)
            .options(selectinload(User.army), selectinload(User.base)).with_for_update())).scalar_one_or_none()
        if player is None or player.army is None or player.base is None:
            raise ValueError("Персонаж не готов")
        handler = (army_crud.train_troops if action == "train_troops" else
                   user_crud.buy_vip if action == "buy_vip" else ACTIONS[action])
        result = await handler(db, player, **args, commit=False)
        response = {"ok": result[0], "message": result[-1], "gold": player.gold_coins,
                    "diamonds": player.diamonds, "troops": player.army.total_troops,
                    "raid_horns": player.raid_horns}
    db.add(GameplayReceipt(account_id=account_id, request_id=request_id,
        payload_hash=fingerprint, response_json=json.dumps(response), created_at=now_utc()))
    await db.flush()
    return response
