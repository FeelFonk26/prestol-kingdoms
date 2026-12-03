"""Caller owns transaction. PostgreSQL row locking required for concurrent production writes."""
import json
from uuid import UUID
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from database.models.user import User
from database.models.platform_identity import PlayerAccount, GameplayReceipt
from database.crud import army_crud, base_crud, user_crud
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
}

async def execute_action(db, account_id, body):
    if not isinstance(body, dict) or not isinstance(body.get("request_id"), str):
        raise ValueError("Invalid request")
    request_id = str(UUID(body["request_id"]))
    action = body.get("action")
    if not isinstance(action, str) or action not in (*ACTIONS, "train_troops", "buy_vip"):
        raise ValueError("Invalid action")
    args = {}
    if action == "train_troops":
        troop, amount = body.get("troop_type"), body.get("amount")
        if not isinstance(troop, str) or troop not in army_crud.TROOP_PRICES or type(amount) is not int or not 1 <= amount <= 1000:
            raise ValueError("Invalid troops")
        args = {"troop_type": troop, "amount": amount}
    elif action == "buy_vip":
        plan = body.get("plan_key")
        if not isinstance(plan, str) or plan not in user_crud.VIP_PLANS:
            raise ValueError("Invalid membership plan")
        args = {"plan_key": plan}
    fingerprint = digest(json.dumps([action, args], sort_keys=True))
    account = (await db.execute(select(PlayerAccount).where(PlayerAccount.id == account_id).with_for_update())).scalar_one_or_none()
    if account is None or account.legacy_telegram_id is None:
        raise ValueError("Character not created")
    receipt = await db.get(GameplayReceipt, (account_id, request_id))
    if receipt:
        if receipt.payload_hash != fingerprint:
            raise ValueError("Request ID conflict")
        return json.loads(receipt.response_json)
    player = (await db.execute(select(User).where(User.telegram_id == account.legacy_telegram_id)
        .options(selectinload(User.army), selectinload(User.base)).with_for_update())).scalar_one_or_none()
    if player is None or player.army is None or player.base is None:
        raise ValueError("Character incomplete")
    handler = (army_crud.train_troops if action == "train_troops" else
               user_crud.buy_vip if action == "buy_vip" else ACTIONS[action])
    result = await handler(db, player, **args, commit=False)
    response = {"ok": result[0], "message": result[-1], "gold": player.gold_coins,
                "diamonds": player.diamonds, "troops": player.army.total_troops}
    db.add(GameplayReceipt(account_id=account_id, request_id=request_id,
        payload_hash=fingerprint, response_json=json.dumps(response), created_at=now_utc()))
    await db.flush()
    return response
