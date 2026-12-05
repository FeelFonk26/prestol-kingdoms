"""Shared chat-first onboarding core for trusted VK/TG *bot update* handlers.

No account is created by entry_state(). The caller authenticates the sender
from VK community Long Poll or Telegram updates, and owns the DB transaction.
This module is additive until the bots are safely switched to one PostgreSQL.
"""
from dataclasses import dataclass
import re
import secrets
from datetime import timedelta
from sqlalchemy import select

from sqlalchemy.ext.asyncio import AsyncSession

from database.models.platform_identity import (
    PlayerAccount, PlatformIdentity, LinkChallenge, ChatLinkPending, RegistrationDraft,
)
from database.models.user import User
from database.crud.user_crud import get_user
from services.platform_accounts import (
    validate_identity, resolve_account, ensure_character,
    issue_link, consume_link, consume_link_from_hash, digest, now_utc, AccountConflict,
)


@dataclass(frozen=True)
class EntryState:
    status: str  # new | legacy | ready | incomplete
    name: str | None = None
    account_id: str | None = None
    request_ref: str | None = None


async def entry_state(db: AsyncSession, platform: str, sender_id: int) -> EntryState:
    """Read-only welcome screen lookup. Called on /start or VK «Начать»."""
    validate_identity(platform, sender_id)
    identity = await db.get(PlatformIdentity, (platform, sender_id))
    if identity:
        account = await db.get(PlayerAccount, identity.account_id)
        if account is None:
            raise ValueError("Broken account identity")
        if account.legacy_telegram_id is not None:
            player = await get_user(db, account.legacy_telegram_id)
            if player:
                return EntryState("ready", player.full_name, account.id)
        return EntryState("incomplete", account_id=account.id)
    # Legacy chat participants must retain their historical hero and resources.
    legacy_key = sender_id if platform == "telegram" else -sender_id
    legacy_user = await db.get(User, legacy_key)
    if legacy_user:
        return EntryState("legacy", legacy_user.full_name)
    return EntryState("new")


def normalize_character_name(value: str) -> str:
    """Single validation for chat and Mini Apps; never render untrusted markup."""
    if not isinstance(value, str):
        raise ValueError("Введите имя персонажа")
    value = " ".join(value.strip().split())
    if not 2 <= len(value) <= 24 or not re.fullmatch(r"[^\W_][\w -]{1,23}", value, re.UNICODE):
        raise ValueError("Имя: 2–24 буквы или цифры; разрешены пробел и дефис")
    if not any(ch.isalpha() for ch in value):
        raise ValueError("Имя должно содержать буквы")
    return value


async def _registration_draft(db: AsyncSession, platform: str, sender_id: int):
    validate_identity(platform, sender_id)
    return (await db.execute(select(RegistrationDraft).where(
        RegistrationDraft.platform == platform,
        RegistrationDraft.external_id == sender_id,
    ).with_for_update())).scalar_one_or_none()


async def begin_registration(db: AsyncSession, platform: str, sender_id: int) -> str:
    """Bot button: ask for a name without granting a character or currency."""
    state = await entry_state(db, platform, sender_id)
    if state.status not in ("new", "incomplete"):
        raise ValueError("Персонаж уже существует: откройте его или используйте привязку")
    draft = await _registration_draft(db, platform, sender_id)
    reference = secrets.token_hex(12)
    if draft:
        draft.name = None
        draft.reference = reference
        draft.expires_at = now_utc() + timedelta(minutes=10)
    else:
        db.add(RegistrationDraft(platform=platform, external_id=sender_id,
                                 name=None, reference=reference,
                                 expires_at=now_utc() + timedelta(minutes=10)))
    await db.flush()
    return reference


async def waiting_for_registration_name(db: AsyncSession, platform: str, sender_id: int) -> bool:
    """Read-only guard so ordinary chat messages are never treated as names."""
    validate_identity(platform, sender_id)
    draft = await db.get(RegistrationDraft, (platform, sender_id))
    return bool(draft and draft.name is None and draft.expires_at > now_utc())


async def propose_registration(db: AsyncSession, platform: str, sender_id: int,
                               proposed_name: str) -> EntryState:
    """Stage a chosen name; create NOTHING until a later explicit confirmation.

    Mini Apps can enter directly via a verified signed-launch request. Bot
    handlers can first call begin_registration to enable natural text input.
    """
    name = normalize_character_name(proposed_name)
    state = await entry_state(db, platform, sender_id)
    if state.status not in ("new", "incomplete"):
        raise ValueError("Уже есть персонаж; новый не создаём")
    draft = await _registration_draft(db, platform, sender_id)
    reference = secrets.token_hex(12)
    if draft:
        draft.name = name
        draft.reference = reference
        draft.expires_at = now_utc() + timedelta(minutes=10)
    else:
        db.add(RegistrationDraft(platform=platform, external_id=sender_id,
                                 name=name, reference=reference,
                                 expires_at=now_utc() + timedelta(minutes=10)))
    await db.flush()
    return EntryState("confirm_registration", name=name, request_ref=reference)


async def cancel_registration(db: AsyncSession, platform: str, sender_id: int,
                              reference: str) -> None:
    """Only the verified owner and current draft reference can cancel."""
    draft = await _registration_draft(db, platform, sender_id)
    if not draft or draft.reference != reference:
        raise ValueError("Это действие уже устарело")
    await db.delete(draft)
    await db.flush()


async def confirm_registration(db: AsyncSession, platform: str, sender_id: int,
                               reference: str) -> EntryState:
    """Consume exact active draft and create one named hero transactionally."""
    draft = await _registration_draft(db, platform, sender_id)
    if not draft or draft.reference != reference or draft.expires_at <= now_utc() or not draft.name:
        raise ValueError("Подтверждение устарело; выбери имя снова")
    existing = await entry_state(db, platform, sender_id)
    if existing.status not in ("new", "incomplete"):
        raise ValueError("Персонаж уже существует; создание отменено")
    name = draft.name
    account = await resolve_account(db, platform, sender_id)
    # Reuse and lock the canonical account, not a per-platform wallet.
    key = await ensure_character(db, account, platform, sender_id, full_name=name)
    player = await get_user(db, key)
    if player is None:
        raise ValueError("Персонаж не создан")
    # An incomplete identity might have been filled by a concurrent login.
    # No rename or duplicated starter grants are allowed in that case.
    if player.full_name != name:
        raise ValueError("Создание изменилось; проверь свой профиль")
    await db.delete(draft)
    await db.flush()
    return EntryState("ready", player.full_name, account.id)


async def create_from_chat(
    db: AsyncSession, platform: str, sender_id: int
) -> EntryState:
    """Only call after explicit create/continue confirmation in a private chat."""
    initial = await entry_state(db, platform, sender_id)
    if initial.status == "ready":
        return initial
    # Incomplete account from an old login becomes a character only on the
    # player's explicit chat button. Legacy VK and TG heroes retain their User.
    # resolve_account reuses an existing PlayerAccount/PlatformIdentity.
    account = await resolve_account(db, platform, sender_id)
    key = await ensure_character(db, account, platform, sender_id)
    user = await get_user(db, key)
    if user is None:
        raise ValueError("Character creation failed")
    return EntryState("ready", user.full_name, account.id)


@dataclass(frozen=True)
class ChatProfile:
    name: str
    gold: int
    diamonds: int
    troops: int
    castle_level: int
    telegram_connected: bool
    vk_connected: bool


async def profile_from_chat(db: AsyncSession, platform: str, sender_id: int) -> ChatProfile:
    """A read-only view of one server character, irrespective of which bot opened it."""
    state = await entry_state(db, platform, sender_id)
    if state.status != "ready" or not state.account_id:
        raise ValueError("A character is required")
    account = await db.get(PlayerAccount, state.account_id)
    if account is None or account.legacy_telegram_id is None:
        raise ValueError("Character unavailable")
    player = await get_user(db, account.legacy_telegram_id)
    if player is None:
        raise ValueError("Character unavailable")
    identities = set((await db.execute(select(PlatformIdentity.platform).where(
        PlatformIdentity.account_id == account.id))).scalars().all())
    troops = (player.army.infantry_count + player.army.archer_count +
              player.army.siege_count) if player.army else 0
    return ChatProfile(
        name=player.full_name or "Воин", gold=player.gold_coins,
        diamonds=player.diamonds, troops=troops,
        castle_level=player.base.hq_level if player.base else 0,
        telegram_connected="telegram" in identities, vk_connected="vk" in identities,
    )


async def issue_link_from_chat(
    db: AsyncSession, platform: str, sender_id: int
) -> tuple[str, str]:
    """Issue a single-use token only for an existing, verified chat identity."""
    state = await entry_state(db, platform, sender_id)
    if state.status != "ready":
        raise ValueError("Create or restore your character before linking")
    target = "telegram" if platform == "vk" else "vk"
    token = await issue_link(db, platform, sender_id, target)
    return token, target


async def preview_link_from_chat(
    db: AsyncSession, token: str, target_platform: str, target_id: int
) -> EntryState:
    """Read-only preview. Must not create target accounts or consume the code."""
    validate_identity(target_platform, target_id)
    if not isinstance(token, str) or len(token) != 43:
        raise ValueError("Invalid link code")
    challenge = await db.get(LinkChallenge, digest(token))
    if (challenge is None or challenge.consumed_at is not None
            or challenge.expires_at <= now_utc()
            or challenge.target_platform != target_platform):
        raise ValueError("Invalid or expired link code")
    linked = await db.get(PlatformIdentity, (target_platform, target_id))
    if linked:
        if linked.account_id == challenge.account_id:
            raise ValueError("Already linked")
        raise AccountConflict("Target already has a different character")
    target_legacy = await db.get(User, target_id if target_platform == "telegram" else -target_id)
    if target_legacy:
        raise AccountConflict("Existing target character requires manual resolution")
    account = await db.get(PlayerAccount, challenge.account_id)
    if account is None or account.legacy_telegram_id is None:
        raise ValueError("Source account has no character")
    user = await get_user(db, account.legacy_telegram_id)
    if user is None:
        raise ValueError("Source character unavailable")
    return EntryState("ready", user.full_name, account.id)


async def confirm_link_from_chat(
    db: AsyncSession, token: str, target_platform: str, target_id: int
) -> EntryState:
    """Only call after explicit confirmation in *target* platform private chat.

    Caller runs this in one DB transaction; failures must roll it back.
    """
    raise ValueError("Source owner approval is required")


async def stage_link_from_chat(
    db: AsyncSession, token: str, target_platform: str, target_id: int
) -> EntryState:
    """Preview and store ONLY the hash for an explicit confirmation button.

    This runs after a private VK message with a link code or Telegram's
    /start bind_<token>. Never create an account or character here.
    """
    preview = await preview_link_from_chat(db, token, target_platform, target_id)
    challenge = await db.get(LinkChallenge, digest(token))
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    marker = await db.get(ChatLinkPending, ("ok_" + target_platform, target_id))
    if marker:
        await db.delete(marker)
    if pending:
        pending.token_hash = challenge.token_hash
        pending.expires_at = challenge.expires_at
    else:
        db.add(ChatLinkPending(
            platform=target_platform, external_id=target_id,
            token_hash=challenge.token_hash, expires_at=challenge.expires_at,
        ))
    await db.flush()
    return EntryState(preview.status, preview.name, preview.account_id, challenge.token_hash[:24])


async def complete_staged_link_from_chat(
    db: AsyncSession, target_platform: str, target_id: int, request_ref: str
) -> EntryState:
    """Finish an issued link in ONE confirmation on the receiving platform.

    The source is already authenticated when issuing a 256-bit, five-minute,
    single-use token. The recipient is independently authenticated by their
    private Telegram/VK bot update and must explicitly confirm the preview.
    Never accept arbitrary source account IDs or an unsigned target identity.
    """
    validate_identity(target_platform, target_id)
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    if (pending is None or pending.expires_at <= now_utc()
            or pending.token_hash[:24] != request_ref):
        raise ValueError("No active link confirmation")
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if (challenge is None or challenge.consumed_at is not None
            or challenge.expires_at <= now_utc()
            or challenge.target_platform != target_platform):
        raise ValueError("Link code expired or already used")
    account = await db.get(PlayerAccount, challenge.account_id)
    if account is None or account.legacy_telegram_id is None:
        raise ValueError("Source character missing")
    if await get_user(db, account.legacy_telegram_id) is None:
        raise ValueError("Source character unavailable")
    # consume_link_from_hash validates conflicts, locks the token via an
    # atomic UPDATE, and enforces the unique account/platform identity.
    account_id = await consume_link_from_hash(
        db, pending.token_hash, target_platform, target_id)
    account = await db.get(PlayerAccount, account_id)
    key = await ensure_character(db, account, target_platform, target_id)
    player = await get_user(db, key)
    if player is None:
        raise ValueError("Linked character unavailable")
    marker = await db.get(ChatLinkPending, ("ok_" + target_platform, target_id))
    if marker is not None:
        await db.delete(marker)
    await db.delete(pending)
    await db.flush()
    return EntryState("ready", player.full_name, account_id)


async def confirm_staged_link_from_chat(
    db: AsyncSession, target_platform: str, target_id: int, request_ref: str = ""
) -> EntryState:
    """Approve the server-stored challenge; never trust a callback's token/ID.

    A caller must derive platform/ID from the authenticated VK/TG bot update,
    and commit this function and the pending deletion as one transaction.
    """
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    if not pending or pending.expires_at <= now_utc() or pending.token_hash[:24] != request_ref:
        raise ValueError("No active request")
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if not challenge or challenge.consumed_at or challenge.expires_at <= now_utc() or challenge.target_platform != target_platform:
        raise ValueError("Invalid request")
    # Persist approval using a separate row keyed by the verified target.
    marker = await db.get(ChatLinkPending, ("ok_" + target_platform, target_id))
    if marker:
        marker.token_hash = pending.token_hash
        marker.expires_at = pending.expires_at
    else:
        db.add(ChatLinkPending(platform="ok_" + target_platform, external_id=target_id,
                               token_hash=pending.token_hash, expires_at=pending.expires_at))
    await db.flush()
    return EntryState("awaiting_owner", account_id=challenge.account_id, request_ref=request_ref)


async def approve_link_from_source(db: AsyncSession, source_platform: str, source_id: int,
                                   target_id: int, request_ref: str = "") -> EntryState:
    """Source owner explicitly selects the destination identity in private chat."""
    validate_identity(source_platform, source_id)
    target_platform = "vk" if source_platform == "telegram" else "telegram"
    validate_identity(target_platform, target_id)
    source = await db.get(PlatformIdentity, (source_platform, source_id))
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    marker = await db.get(ChatLinkPending, ("ok_" + target_platform, target_id))
    if marker is None or pending is None or marker.token_hash != pending.token_hash or marker.expires_at <= now_utc() or pending.token_hash[:24] != request_ref:
        raise ValueError("Target approval required")
    if source is None or pending is None:
        raise ValueError("No pending request")
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if challenge is None or challenge.account_id != source.account_id:
        raise ValueError("Request belongs to another owner")
    validate_identity(target_platform, target_id)
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    if not pending or pending.expires_at <= now_utc():
        raise ValueError("No active confirmation; request a new link")
    # Re-check everything at confirm time. A user may have created a second
    # character after seeing the preview; don't silently merge that identity.
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if (challenge is None or challenge.consumed_at
            or challenge.expires_at <= now_utc()
            or challenge.target_platform != target_platform):
        raise ValueError("Link code expired or already used")
    existing = await db.get(PlatformIdentity, (target_platform, target_id))
    if existing and existing.account_id != challenge.account_id:
        raise AccountConflict("Existing target character cannot be merged")
    legacy_id = target_id if target_platform == "telegram" else -target_id
    legacy = await db.get(User, legacy_id)
    account = await db.get(PlayerAccount, challenge.account_id)
    if not account or account.legacy_telegram_id is None:
        raise ValueError("Source account has no character")
    if legacy and account.legacy_telegram_id != legacy_id:
        raise AccountConflict("Target has a different legacy character")
    account_id = await consume_link_from_hash(
        db, pending.token_hash, target_platform, target_id
    )
    account = await db.get(PlayerAccount, account_id)
    key = await ensure_character(db, account, target_platform, target_id)
    player = await get_user(db, key)
    if player is None:
        raise ValueError("Linked player unavailable")
    await db.delete(marker)
    await db.delete(pending)
    await db.flush()
    return EntryState("ready", player.full_name, account_id)


async def cancel_staged_link_from_chat(
    db: AsyncSession, target_platform: str, target_id: int, request_ref: str
) -> None:
    """Cancel only the exact pending confirmation."""
    validate_identity(target_platform, target_id)
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target_platform,
        ChatLinkPending.external_id == target_id).with_for_update())).scalar_one_or_none()
    if pending is None or pending.token_hash[:24] != request_ref:
        raise ValueError("Request changed")
    marker = await db.get(ChatLinkPending, ("ok_" + target_platform, target_id))
    if marker:
        await db.delete(marker)
    if pending:
        await db.delete(pending)
    await db.flush()


async def pending_link_for_target(
    db: AsyncSession, platform: str, sender_id: int
) -> EntryState | None:
    """Read-only linking progress for a recipient that has no character yet.

    A target's confirmation is not an account link: the originating hero
    must approve the request as a second independent, verified identity.
    Show the pending state instead of misleading the player with "create hero".
    Expired/cancelled challenges are never displayed as valid.
    """
    validate_identity(platform, sender_id)
    identity = await db.get(PlatformIdentity, (platform, sender_id))
    if identity is not None:
        return None
    pending = await db.get(ChatLinkPending, (platform, sender_id))
    if not pending or pending.expires_at <= now_utc():
        return None
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if not challenge or challenge.expires_at <= now_utc() or challenge.consumed_at is not None:
        return None
    if challenge.target_platform != platform:
        return None
    account = await db.get(PlayerAccount, challenge.account_id)
    if not account or account.legacy_telegram_id is None:
        return None
    player = await get_user(db, account.legacy_telegram_id)
    if player is None:
        return None
    marker = await db.get(ChatLinkPending, ("ok_" + platform, sender_id))
    owner_awaited = bool(marker and marker.token_hash == pending.token_hash
                         and marker.expires_at > now_utc())
    return EntryState("awaiting_owner" if owner_awaited else "awaiting_target",
                      player.full_name, account.id, pending.token_hash[:24])


async def owner_requests(db: AsyncSession, platform: str, sender_id: int):
    validate_identity(platform, sender_id)
    source = await db.get(PlatformIdentity, (platform, sender_id))
    if source is None:
        return []
    target = "vk" if platform == "telegram" else "telegram"
    rows = (await db.execute(select(ChatLinkPending).join(LinkChallenge,
        ChatLinkPending.token_hash == LinkChallenge.token_hash).where(
        ChatLinkPending.platform == "ok_" + target,
        ChatLinkPending.expires_at > now_utc(),
        LinkChallenge.account_id == source.account_id,
        LinkChallenge.consumed_at.is_(None)))).scalars().all()
    return [(row.external_id, row.token_hash[:24]) for row in rows]


async def reject_owner_request(db: AsyncSession, platform: str, sender_id: int,
                               target_id: int, request_ref: str) -> None:
    if (target_id, request_ref) not in await owner_requests(db, platform, sender_id):
        raise ValueError("No active request")
    target = "vk" if platform == "telegram" else "telegram"
    pending = (await db.execute(select(ChatLinkPending).where(
        ChatLinkPending.platform == target, ChatLinkPending.external_id == target_id
    ).with_for_update())).scalar_one_or_none()
    if pending is None or pending.token_hash[:24] != request_ref:
        raise ValueError("Request changed")
    challenge = await db.get(LinkChallenge, pending.token_hash)
    if challenge is None or challenge.consumed_at is not None:
        raise ValueError("Request expired")
    challenge.consumed_at = now_utc()
    await cancel_staged_link_from_chat(db, target, target_id, request_ref)
