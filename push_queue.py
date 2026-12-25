"""File PostgreSQL des push. Aucun appel réseau dans une transaction SQL."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Time, and_, cast, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from database import SessionLocal
from log import api_log
from models import (
    Notification, NotificationRecipient, PushDelivery, PushPreference,
    PushSettings, PushSubscription, ShoppingList, Users,
)
from notification_policy import PUSH_TTL, ZONE, push_enabled
from push_service import PushResult, PushService

POLL_SECONDS = 5
LEASE = timedelta(seconds=90)
RETRY_SECONDS = (30, 120, 600)
MAX_ATTEMPTS = len(RETRY_SECONDS) + 1


def _eligible(notification_id, user_ids):
    """Le push peut être activé indépendamment de la boîte de réception."""
    local = cast(func.timezone(ZONE, func.now()), Time)
    start, end = PushSettings.quiet_start, PushSettings.quiet_end
    quiet = and_(PushSettings.quiet_enabled.is_(True), or_(
        and_(start < end, local >= start, local < end),
        and_(start > end, or_(local >= start, local < end)),
    ))
    return (
        select(PushSubscription)
        .join(Users, Users.id == PushSubscription.user_id)
        .join(Notification, Notification.house_id == Users.house_id)
        .join(PushPreference, and_(PushPreference.user_id == Users.id,
                                   PushPreference.type == Notification.type))
        .outerjoin(PushSettings, PushSettings.user_id == Users.id)
        .outerjoin(NotificationRecipient, and_(NotificationRecipient.user_id == Users.id,
                                               NotificationRecipient.notification_id == Notification.id))
        .where(
            Notification.id == notification_id, Notification.type.in_(list(PUSH_TTL)),
            Users.id.in_(user_ids), Notification.actor_id.is_distinct_from(Users.id),
            NotificationRecipient.read_at.is_(None), NotificationRecipient.dismissed_at.is_(None),
            PushPreference.enabled.is_(True), ~quiet,
            PushSubscription.enabled.is_(True), PushSubscription.revoked_at.is_(None),
            or_(PushSubscription.expires_at.is_(None), PushSubscription.expires_at > func.now()),
        )
    )


def enqueue(db, *, notification_id: int, user_ids, ttl: int) -> int:
    """Destinataires explicites fournis par le métier. L'appelant garde la transaction."""
    if type(ttl) is not int or not 1 <= ttl <= 86400:
        raise ValueError("Durée push invalide")
    ids = set(user_ids)
    if not ids or not push_enabled():
        return 0
    if any(type(uid) is not int or uid <= 0 for uid in ids):
        raise ValueError("Destinataire push invalide")
    db.flush()
    expiry = Notification.created_at + timedelta(seconds=ttl)
    candidates = _eligible(notification_id, ids).where(expiry > func.now()).with_only_columns(
        Notification.id, PushSubscription.user_id, PushSubscription.id, expiry,
    )
    statement = insert(PushDelivery).from_select(
        ["notification_id", "user_id", "subscription_id", "expires_at"], candidates,
    ).on_conflict_do_nothing(constraint="uq_push_delivery_device").returning(PushDelivery.id)
    return len(db.scalars(statement).all())


@dataclass(frozen=True)
class Claim:
    delivery_id: int
    attempt: int
    device: PushSubscription
    expires_at: datetime
    kind: str | None
    preview: tuple[str, str] | None


def _still_current(db, notification, user_id):
    # Le type principal d'un point mixte ne couvre que les dates à venir.
    if notification.type == "fridge.expiry" and notification.event_key.endswith(":mixed"):
        if not db.scalar(select(PushPreference.enabled).where(
                PushPreference.user_id == user_id, PushPreference.type == "fridge.expired")):
            return False
    status = {"shopping.created": "preparation", "shopping.started": "in_progress",
              "shopping.completed": "completed"}.get(notification.type)
    if status is None:
        return True
    return db.scalar(select(ShoppingList.status).where(
        ShoppingList.id == notification.payload.get("shopping_list_id"),
        ShoppingList.house_id == notification.house_id,
    )) == status


def _claim(db):
    due = or_(
        and_(PushDelivery.status == "pending", PushDelivery.next_attempt_at <= func.now()),
        and_(PushDelivery.status == "sending", PushDelivery.lease_until <= func.now()),
    )
    delivery = db.scalar(select(PushDelivery).where(due)
                         .order_by(PushDelivery.next_attempt_at, PushDelivery.id)
                         .limit(1).with_for_update(skip_locked=True))
    if delivery is None:
        return None
    now = db.scalar(select(func.now()))
    if delivery.expires_at <= now:
        delivery.status = "expired"
    elif delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = "failed"
        delivery.error_code = "ATTEMPTS_EXHAUSTED"
    else:
        candidate = db.execute(_eligible(delivery.notification_id, [delivery.user_id])
                               .add_columns(Notification, PushSettings.hide_content)
                               .where(PushSubscription.id == delivery.subscription_id)).one_or_none()
        if candidate is None or not _still_current(db, candidate[1], delivery.user_id):
            delivery.status = "cancelled"
            delivery.error_code = "NOT_ELIGIBLE"
        else:
            device, notification, hide_content = candidate
            delivery.status = "sending"
            delivery.attempts += 1
            delivery.lease_until = now + LEASE
            delivery.error_code = None
            db.expunge(device)
            kind = notification.type if hide_content is False else None
            preview = (notification.title, notification.message) if kind else None
            return Claim(delivery.id, delivery.attempts, device, delivery.expires_at, kind, preview)
    delivery.lease_until = None
    return True  # Une ligne traitée sans appel réseau.


def _finish(db, claim, result):
    # Une réponse tardive ne doit jamais écraser une reprise par une autre instance.
    delivery = db.scalar(select(PushDelivery).where(
        PushDelivery.id == claim.delivery_id, PushDelivery.status == "sending",
        PushDelivery.attempts == claim.attempt,
    ).with_for_update())
    if delivery is None:
        return
    now = db.scalar(select(func.now()))
    delivery.lease_until = None
    delivery.error_code = result.code
    if result.status == "accepted":
        delivery.status = "accepted"
        delivery.accepted_at = now
    elif result.status == "gone":
        delivery.status = "failed"
        db.execute(update(PushSubscription).where(
            PushSubscription.id == claim.device.id,
            PushSubscription.user_id == claim.device.user_id,
            PushSubscription.last_seen_at == claim.device.last_seen_at,
        ).values(enabled=False, revoked_at=now))
    elif result.status == "retry" and claim.attempt < MAX_ATTEMPTS:
        delay = max(RETRY_SECONDS[claim.attempt - 1], result.retry_after or 0)
        if delay >= (delivery.expires_at - now).total_seconds():
            delivery.status = "expired"
        else:
            delivery.status = "pending"
            delivery.next_attempt_at = now + timedelta(seconds=delay)
    elif result.status in ("cancelled", "expired"):
        delivery.status = result.status
    else:
        delivery.status = "failed"


def process_one(service, sessions=SessionLocal) -> bool:
    with sessions.begin() as db:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        db.execute(text("SET LOCAL statement_timeout = '10s'"))
        claim = _claim(db)
    if not isinstance(claim, Claim):
        return bool(claim)

    # La connexion est rendue au pool pendant la requête au fournisseur.
    ttl = int((claim.expires_at - datetime.now(claim.expires_at.tzinfo)).total_seconds())
    try:
        result = (service.send(claim.device, user_id=claim.device.user_id, ttl=ttl, kind=claim.kind,
                               delivery_id=claim.delivery_id, preview=claim.preview)
                  if ttl > 0 else PushResult("expired"))
    except Exception as exc:
        api_log("push.send.failed", level="ERROR", data={"error": type(exc).__name__})
        result = PushResult("retry", "TRANSPORT_ERROR")

    with sessions.begin() as db:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        db.execute(text("SET LOCAL statement_timeout = '10s'"))
        _finish(db, claim, result)
    return True


async def _loop(stop):
    service = None
    while not stop.is_set():
        try:
            if service is None:
                service = await asyncio.to_thread(PushService.from_env)
            if service is None:
                return
            if await asyncio.to_thread(process_one, service):
                continue
        except Exception as exc:
            api_log("push.queue.failed", level="ERROR", data={"error": type(exc).__name__})
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS if service else 60)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def push_worker():
    stop = asyncio.Event()
    task = asyncio.create_task(_loop(stop), name="nestboard-push")
    try:
        yield
    finally:
        stop.set()
        await task
