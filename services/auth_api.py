"""Authentication HTTP routes. Mount explicitly on a trusted HTTPS backend."""
import os
from datetime import datetime, timezone
from uuid import UUID
from services.vk_auth import verify_vk_session, VKAuthError
from aiohttp import web
from sqlalchemy.exc import IntegrityError
from core.database import AsyncSessionLocal
from core.config import settings
from services.telegram_auth import verify_telegram_launch, TelegramLaunchError
from services.platform_accounts import resolve_account, claim_verified_auth, consume_link, issue_link, ensure_character, AccountConflict
from database.models.platform_identity import PlatformIdentity, PlayerAccount
from database.models.user import User
from database.models.base import UserBase
from database.models.battle import BattleLog
from sqlalchemy import select, or_
from sqlalchemy.orm import aliased
from database.crud.user_crud import get_user
from services.game_sessions import issue_session, authenticate_session, revoke_session
from services.chat_onboarding import propose_registration, confirm_registration, cancel_registration
from services.battle_engine import peek_raid_horns
from services.game_rankings import top_characters
from services.inventory import inventory_summary


def bearer(request):
    value = request.headers.get("Authorization", "")
    if not value.startswith("Bearer "):
        raise ValueError("Missing session")
    return value[7:]



async def account_status(request):
    """Check a signed platform launch without creating an account or character.

    Recognized identities can auto-resume. New identities must explicitly choose
    a fresh character or supply a link code to avoid accidental duplicates.
    """
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Invalid request")
        platform = body.get("platform")
        if platform == "telegram":
            if not isinstance(body.get("initData"), str):
                raise ValueError("Invalid Telegram launch")
            uid, _, _ = verify_telegram_launch(body["initData"], settings.BOT_TOKEN)
        elif platform == "vk":
            if not settings.VK_APP_SECRET or not isinstance(body.get("launch_params"), str):
                raise ValueError("Invalid VK launch")
            uid, _, _ = verify_vk_session(
                body["launch_params"], settings.VK_APP_SECRET, settings.VK_APP_ID
            )
        else:
            raise ValueError("Unknown platform")
        async with AsyncSessionLocal() as db:
            identity = await db.get(PlatformIdentity, (platform, uid))
            account = await db.get(PlayerAccount, identity.account_id) if identity else None
            has_character = bool(account and account.legacy_telegram_id is not None
                                 and await db.get(User, account.legacy_telegram_id))
            # Existing Telegram heroes from the live SQLite snapshot are
            # eligible for restoration without a duplicate character.
            legacy = bool(not identity and await db.get(
                User, uid if platform == "telegram" else -uid))
            # Only public, server-configured chat destinations are returned.
            # Both Mini Apps send first-time players back to the correct bot.
            chat_url = (
                f"https://t.me/{settings.BOT_USERNAME}"
                if platform == "telegram" else
                (f"https://vk.me/club{settings.VK_GROUP_ID}"
                 if settings.VK_GROUP_ID > 0 else None)
            )
            return web.json_response({
                "recognized": has_character or legacy,
                "platform": platform,
                "chat_url": chat_url,
            }, headers={"Cache-Control": "no-store"})
    except (VKAuthError, TelegramLaunchError) as error:
        # Fixed reason codes only. Never return credentials or signed launch data.
        return web.json_response(
            {"error": "authentication_failed", "reason": error.code}, status=401,
            headers={"Cache-Control": "no-store"}
        )
    except (ValueError, KeyError, IntegrityError):
        return web.json_response({"error": "authentication_failed"}, status=401,
                                 headers={"Cache-Control": "no-store"})



def signed_registration_identity(body):
    """Verify origin cryptographically for BOTH draft and final approval."""
    if not isinstance(body, dict):
        raise ValueError("Invalid request")
    platform = body.get("platform")
    if platform == "telegram":
        if not isinstance(body.get("initData"), str):
            raise ValueError("Invalid Telegram launch")
        uid, signature, expiry = verify_telegram_launch(body["initData"], settings.BOT_TOKEN)
    elif platform == "vk":
        if not settings.VK_APP_SECRET or not isinstance(body.get("launch_params"), str):
            raise ValueError("Invalid VK launch")
        uid, signature, expiry = verify_vk_session(
            body["launch_params"], settings.VK_APP_SECRET, settings.VK_APP_ID
        )
    else:
        raise ValueError("Invalid platform")
    return platform, uid, signature, expiry


async def registration_preview(request):
    """Verified Mini App explicitly enters a name; no user/account is created."""
    try:
        body = await request.json()
        platform, uid, _, _ = signed_registration_identity(body)
    except (VKAuthError, ValueError, KeyError, TypeError):
        return web.json_response({"error": "authentication_failed"}, status=401,
                                 headers={"Cache-Control": "no-store"})
    try:
        async with AsyncSessionLocal() as db, db.begin():
            draft = await propose_registration(db, platform, uid, body.get("name"))
        return web.json_response({"name": draft.name, "reference": draft.request_ref,
            "expires_in_seconds": 600}, headers={"Cache-Control": "no-store"})
    except (ValueError, KeyError, IntegrityError):
        return web.json_response({"error": "registration_rejected"}, status=409,
                                 headers={"Cache-Control": "no-store"})


async def registration_confirm(request):
    """Second explicit signed action creates exactly one canonical character."""
    try:
        body = await request.json()
        platform, uid, signature, expiry = signed_registration_identity(body)
    except (VKAuthError, ValueError, KeyError, TypeError):
        return web.json_response({"error": "authentication_failed"}, status=401,
                                 headers={"Cache-Control": "no-store"})
    try:
        reference = body.get("reference")
        if not isinstance(reference, str) or len(reference) != 24:
            raise ValueError("Invalid confirmation")
        async with AsyncSessionLocal() as db, db.begin():
            created = await confirm_registration(db, platform, uid, reference)
            await claim_verified_auth(db, platform, signature,
                datetime.fromtimestamp(expiry, timezone.utc).replace(tzinfo=None))
            token = await issue_session(db, platform, uid)
        return web.json_response({"token": token, "account_id": created.account_id,
                                  "name": created.name}, headers={"Cache-Control": "no-store"})
    except (ValueError, KeyError, IntegrityError):
        return web.json_response({"error": "registration_rejected"}, status=409,
                                 headers={"Cache-Control": "no-store"})


async def registration_cancel(request):
    """A signed user can revoke only their own pending name and reference."""
    try:
        body = await request.json()
        platform, uid, _, _ = signed_registration_identity(body)
    except (VKAuthError, ValueError, KeyError, TypeError):
        return web.json_response({"error": "authentication_failed"}, status=401,
                                 headers={"Cache-Control": "no-store"})
    try:
        reference = body.get("reference")
        if not isinstance(reference, str) or len(reference) != 24:
            raise ValueError("Invalid confirmation")
        async with AsyncSessionLocal() as db, db.begin():
            await cancel_registration(db, platform, uid, reference)
    except (ValueError, IntegrityError):
        return web.json_response({"error": "registration_rejected"}, status=409,
                                 headers={"Cache-Control": "no-store"})
    return web.Response(status=204, headers={"Cache-Control": "no-store"})


async def telegram_login(request):
    try:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("initData"), str):
            raise ValueError("Invalid request")
        uid, signature, expiry = verify_telegram_launch(body["initData"], settings.BOT_TOKEN)
        async with AsyncSessionLocal() as db, db.begin():
            identity = await db.get(PlatformIdentity, ("telegram", uid))
            if identity is None:
                # A player from pre-migration Telegram is not a new signup.
                # Reattach the already-existing character, without any bonus.
                if await db.get(User, uid) is None:
                    return web.json_response(
                        {"error": "registration_required"}, status=409,
                        headers={"Cache-Control": "no-store"}
                    )
                account = await resolve_account(db, "telegram", uid)
            else:
                account = await db.get(PlayerAccount, identity.account_id)
            if (account is None or account.legacy_telegram_id is None
                    or await db.get(User, account.legacy_telegram_id) is None):
                return web.json_response(
                    {"error": "registration_required"}, status=409,
                    headers={"Cache-Control": "no-store"}
                )
            await claim_verified_auth(db, "telegram", signature,
                datetime.fromtimestamp(expiry, timezone.utc).replace(tzinfo=None))
            token = await issue_session(db, "telegram", uid)
            account_id = account.id
    except TelegramLaunchError as error:
        return web.json_response(
            {"error": "authentication_failed", "reason": error.code},
            status=401, headers={"Cache-Control": "no-store"}
        )
    except (ValueError, IntegrityError):
        return web.json_response(
            {"error": "authentication_failed"}, status=401,
            headers={"Cache-Control": "no-store"}
        )
    return web.json_response({"token": token, "account_id": account_id},
                             headers={"Cache-Control": "no-store"})


async def me(request):
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            return web.json_response({"account_id": record.account_id, "platform": record.platform},
                                     headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401)


async def logout(request):
    try:
        async with AsyncSessionLocal() as db, db.begin():
            await revoke_session(db, bearer(request))
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401)
    return web.Response(status=204)


async def create_link(request):
    try:
        async with AsyncSessionLocal() as db, db.begin():
            record = await authenticate_session(db, bearer(request))
            identity = (await db.execute(select(PlatformIdentity).where(
                PlatformIdentity.account_id == record.account_id,
                PlatformIdentity.platform == record.platform
            ))).scalar_one()
            target = "vk" if record.platform == "telegram" else "telegram"
            token = await issue_link(db, record.platform, identity.external_id, target)
    except (ValueError, IntegrityError):
        return web.json_response({"error": "link_failed"}, status=400)
    # Direct links are convenience-only. The destination bot requires an
    # authenticated private-chat Start and an explicit confirm button.
    chat_url = (
        f"https://t.me/{settings.BOT_USERNAME}?start=bind_{token}"
        if target == "telegram" else
        (f"https://vk.me/club{settings.VK_GROUP_ID}?ref=bind_{token}"
         if settings.VK_GROUP_ID > 0 else None)
    )
    return web.json_response({
        "link_token": token, "target_platform": target, "chat_url": chat_url
    }, headers={"Cache-Control": "no-store"})


async def link_telegram(request):
    """Do not let a Mini App bypass private-chat confirmation for linking.

    A valid one-time code still requires its destination platform's real bot
    update and explicit confirmation through services.chat_onboarding.
    """
    return web.json_response(
        {"error": "chat_link_required"}, status=409,
        headers={"Cache-Control": "no-store"}
    )

async def vk_login(request):
    secret = settings.VK_APP_SECRET
    if not secret:
        return web.json_response({"error": "vk_unavailable"}, status=503)
    try:
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("launch_params"), str):
            raise ValueError("Invalid request")
        uid, signature, expiry = verify_vk_session(
            body["launch_params"], secret, settings.VK_APP_ID)
        async with AsyncSessionLocal() as db, db.begin():
            if "link_token" in body:
                return web.json_response(
                    {"error": "chat_link_required"}, status=409,
                    headers={"Cache-Control": "no-store"}
                )
            identity = await db.get(PlatformIdentity, ("vk", uid))
            if identity is None and await db.get(User, -uid) is not None:
                account = await resolve_account(db, "vk", uid)
                await ensure_character(db, account, "vk", uid)
            else:
                account = await db.get(PlayerAccount, identity.account_id) if identity else None
            if (account is None or account.legacy_telegram_id is None
                    or await db.get(User, account.legacy_telegram_id) is None):
                return web.json_response(
                    {"error": "registration_required"}, status=409,
                    headers={"Cache-Control": "no-store"}
                )
            await claim_verified_auth(db, "vk", signature,
                datetime.fromtimestamp(expiry, timezone.utc).replace(tzinfo=None))
            account_id = account.id
            token = await issue_session(db, "vk", uid)
    except AccountConflict:
        return web.json_response({"error": "account_conflict"}, status=409,
                                 headers={"Cache-Control": "no-store"})
    except VKAuthError as error:
        return web.json_response(
            {"error": "authentication_failed", "reason": error.code}, status=401,
            headers={"Cache-Control": "no-store"}
        )
    except (ValueError, IntegrityError, KeyError):
        return web.json_response({"error": "authentication_failed"}, status=401)
    return web.json_response({"token": token, "account_id": account_id},
                             headers={"Cache-Control": "no-store"})


async def player_profile(request):
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            account = await db.get(PlayerAccount, record.account_id)
            if account is None:
                raise ValueError("Missing account")
            player = await get_user(db, account.legacy_telegram_id) if account.legacy_telegram_id is not None else None
            if player is None or player.army is None or player.base is None:
                return web.json_response({"error": "character_not_created"}, status=409,
                                         headers={"Cache-Control": "no-store"})
            identities = (await db.execute(select(PlatformIdentity).where(PlatformIdentity.account_id == account.id))).scalars().all()
            connected = {identity.platform for identity in identities}
            from database.models.platform_identity import FortuneWheelState, DailyStreakState
            streak = await db.get(DailyStreakState, account.id)
            wheel = await db.get(FortuneWheelState, account.id)
            horns, next_horn_seconds = peek_raid_horns(player)
            return web.json_response({
                "account_id": account.id,
                "platform": record.platform,
                "platform_external_id": next((item.external_id for item in identities if item.platform == record.platform), None),
                "connected_accounts": {"telegram": "telegram" in connected, "vk": "vk" in connected},
                "name": player.full_name,
                "gold": player.gold_coins,
                "diamonds": player.diamonds,
                "inventory": await inventory_summary(db, player.telegram_id),
                "is_vip": player.is_vip,
                "raid_horns": horns,
                "next_horn_seconds": next_horn_seconds,
                "last_horn_regen": player.last_horn_regen.isoformat() + "Z" if player.last_horn_regen else None,
                "daily_claimed_at": player.daily_claimed_at.isoformat() + "Z" if player.daily_claimed_at else None,
                "next_streak_day": streak.next_day if streak else 1,
                "wheel_last_free_spin_at": wheel.last_free_spin_at.isoformat() + "Z" if wheel and wheel.last_free_spin_at else None,
                "membership_expires_at": player.membership_expires_at.isoformat() + "Z" if player.membership_expires_at else None,
                "army": {k: getattr(player.army, k) for k in ("infantry_count", "archer_count", "siege_count", "barracks_level")},
                "base": {k: getattr(player.base, k) for k in ("hq_level", "wall_level", "wall_hp", "max_wall_hp", "defense_turret_level", "defense_power", "collector_level")},
                "last_collected_at": player.base.last_collected_at.isoformat() + "Z" if player.base.last_collected_at else None,
                "shield_until": player.base.shield_until.isoformat() + "Z" if player.base.shield_until else None
            }, headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401)



async def player_avatar(request):
    """Authenticated, optional profile photo from the linked Telegram identity.

    Never send a Telegram Bot API file URL to the browser: it embeds the secret
    bot token. If the user has no public photo, the client shows their initial.
    """
    headers = {"Cache-Control": "private, no-store",
               "X-Content-Type-Options": "nosniff",
               "Referrer-Policy": "no-referrer"}
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            identity = (await db.execute(select(PlatformIdentity).where(
                PlatformIdentity.account_id == record.account_id,
                PlatformIdentity.platform == "telegram"
            ))).scalar_one_or_none()
            telegram_id = identity.external_id if identity else None
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401, headers=headers)
    if telegram_id is None:
        return web.Response(status=204, headers=headers)
    from services.profile_avatar import fetch_telegram_avatar
    data = await fetch_telegram_avatar(telegram_id, settings.BOT_TOKEN)
    if not data:
        return web.Response(status=204, headers=headers)
    if data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return web.Response(status=204, headers=headers)
    return web.Response(body=data, content_type=mime, headers=headers)

async def public_leaderboard(request):
    """Read-only canonical character rankings, never platform or internal IDs."""
    mode = request.query.get("mode", "gold")
    if mode not in ("gold", "army", "castle"):
        return web.json_response({"error": "invalid_leaderboard"}, status=400,
                                 headers={"Cache-Control": "no-store"})
    try:
        async with AsyncSessionLocal() as db:
            await authenticate_session(db, bearer(request))
            rows = await top_characters(db, mode)
        return web.json_response({"mode": mode, "players": rows},
                                 headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})


async def raid_opponents(request):
    """Show public targets by opaque game account ID, never internal TG/VK IDs."""
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            after = request.query.get("after")
            exact = request.query.get("target_account_id")
            if after and exact:
                raise ValueError("Conflicting opponent filters")
            base_query = (select(PlayerAccount.id, User.full_name,
                                 UserBase.hq_level, UserBase.shield_until)
                .join(User, PlayerAccount.legacy_telegram_id == User.telegram_id)
                .join(UserBase, UserBase.user_id == User.telegram_id)
                .where(PlayerAccount.id != record.account_id))
            for value in (after, exact):
                if value and str(UUID(value)) != value:
                    raise ValueError("Invalid opponent cursor")
            if after:
                base_query = base_query.where(PlayerAccount.id > after)
            if exact:
                base_query = base_query.where(PlayerAccount.id == exact)
            rows = (await db.execute(
                base_query.order_by(PlayerAccount.id).limit(21)
            )).all()
            next_after = rows[19].id if len(rows) > 20 and not exact else None
            rows = rows[:20]
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            return web.json_response({"next_after": next_after, "opponents": [
                {"account_id": row.id, "name": row.full_name[:80],
                 "castle_level": row.hq_level,
                 "shielded": bool(row.shield_until and row.shield_until > now)}
                for row in rows
            ]}, headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})


async def raid_history(request):
    """Only battle reports involving the authenticated canonical character."""
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            account = await db.get(PlayerAccount, record.account_id)
            if account is None or account.legacy_telegram_id is None:
                raise ValueError("No character")
            key = account.legacy_telegram_id
            attacker = aliased(User)
            defender = aliased(User)
            entries = (await db.execute(
                select(BattleLog, attacker.full_name, defender.full_name)
                .join(attacker, attacker.telegram_id == BattleLog.attacker_id)
                .join(defender, defender.telegram_id == BattleLog.defender_id)
                .where(or_(BattleLog.attacker_id == key, BattleLog.defender_id == key))
                .order_by(BattleLog.id.desc()).limit(20)
            )).all()
            return web.json_response({"battles": [
                {"id": row.id, "attacker": source[:80], "defender": target[:80],
                 "role": "attacker" if row.attacker_id == key else "defender",
                 "victory": row.winner_id == key,
                 "gold_transferred": row.loot_gold,
                 "diamonds_transferred": row.loot_diamonds,
                 "wall_damage": row.wall_damage,
                 "occurred_at": row.created_at.isoformat() + "Z"}
                for row, source, target in entries
            ]}, headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})


async def marketplace_overview(request):
    """One escrow-backed, authenticated market view for both Mini Apps."""
    from database.crud.market_crud import get_active_listings, ALLOWED_ITEM_TYPES
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            account = await db.get(PlayerAccount, record.account_id)
            if account is None or account.legacy_telegram_id is None:
                raise ValueError("Character unavailable")
            own = account.legacy_telegram_id
            listings = await get_active_listings(db, limit=30)
            inventory = await inventory_summary(db, own)
            return web.json_response({
                "inventory": inventory,
                "item_types": ALLOWED_ITEM_TYPES,
                "listings": [
                    {
                        "id": listing.id,
                        "type": listing.item_type,
                        "name": listing.item_name,
                        "currency": listing.currency,
                        "price": listing.price,
                        "seller_name": listing.seller.full_name if listing.seller else "Игрок",
                        "mine": listing.seller_id == own,
                    }
                    for listing in listings
                ],
            }, headers={"Cache-Control": "no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})


async def world_overview(request):
    """Read-only authenticated shared-world atlas, no territory mutations.

    Auth is bound to the canonical game session (Telegram or VK). Province
    coordinates/owners are read exclusively from PostgreSQL, never the client.
    """
    from database.models.world import WorldProvince, WorldKingdom, WorldMembership
    try:
        async with AsyncSessionLocal() as db:
            record = await authenticate_session(db, bearer(request))
            provinces = (await db.execute(
                select(WorldProvince).order_by(WorldProvince.id)
            )).scalars().all()
            kingdoms = (await db.execute(
                select(WorldKingdom).order_by(WorldKingdom.id)
            )).scalars().all()
            membership = await db.get(WorldMembership, record.account_id)
            return web.json_response({
                "region": "eastern_europe",
                "phase": "geographic_beta",
                "boundaries_confirmed": False,
                "ownership_actions_enabled": False,
                "kingdom_id": membership.kingdom_id if membership else None,
                "kingdoms": [{
                    "id": item.id, "name": item.name,
                    "capital_province_id": item.capital_province_id
                } for item in kingdoms],
                "provinces": [{
                    "id": item.id, "name": item.name,
                    "lat": item.center_lat, "lon": item.center_lon,
                    "owner_kingdom_id": item.owner_kingdom_id,
                    "ownership_revision": item.ownership_revision,
                } for item in provinces],
            }, headers={"Cache-Control": "private, no-store"})
    except ValueError:
        return web.json_response({"error": "unauthorized"}, status=401,
                                 headers={"Cache-Control": "no-store"})


async def gameplay_action(request):
    from services.gameplay_actions import execute_action
    try:
        async with AsyncSessionLocal() as db, db.begin():
            record = await authenticate_session(db, bearer(request))
            account_id = record.account_id
            if db.get_bind().dialect.name != "postgresql":
                return web.json_response({"error": "transaction_backend_required"}, status=503)
            body = await request.json()
            result = await execute_action(db, account_id, body)
    except (ValueError, IntegrityError):
        return web.json_response({"error": "action_rejected"}, status=400)
    return web.json_response(result, headers={"Cache-Control": "no-store"})


def register_auth_routes(app):
    app.router.add_post("/api/player/action", gameplay_action)
    app.router.add_get("/api/player/profile", player_profile)
    app.router.add_get("/api/player/avatar", player_avatar)
    app.router.add_get("/api/player/market", marketplace_overview)
    app.router.add_get("/api/player/opponents", raid_opponents)
    app.router.add_get("/api/player/battles", raid_history)
    app.router.add_get("/api/player/leaderboard", public_leaderboard)
    app.router.add_get("/api/player/world", world_overview)
    app.router.add_post("/api/auth/status", account_status)
    app.router.add_post("/api/auth/register/preview", registration_preview)
    app.router.add_post("/api/auth/register/confirm", registration_confirm)
    app.router.add_post("/api/auth/register/cancel", registration_cancel)
    app.router.add_post("/api/auth/vk", vk_login)
    app.router.add_post("/api/auth/link", create_link)
    app.router.add_post("/api/auth/link/telegram", link_telegram)
    app.router.add_post("/api/auth/telegram", telegram_login)
    app.router.add_get("/api/auth/me", me)
    app.router.add_post("/api/auth/logout", logout)
