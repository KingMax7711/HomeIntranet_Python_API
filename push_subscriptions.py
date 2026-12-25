"""Abonnements du compte authentifié. L'appelant contrôle la transaction et le consentement."""
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from models import PushSubscription
from push_service import InvalidSubscription, PushService


def subscribe(db: Session, service: PushService, *, user_id: int, info: dict,
              device_name: str, expires_at: datetime | None = None) -> int:
    name = device_name.strip()
    now = datetime.now(timezone.utc)
    if not 1 <= len(name) <= 80 or not name.isprintable():
        raise InvalidSubscription("Nom d’appareil invalide")
    if expires_at is not None and (expires_at.tzinfo is None or expires_at <= now):
        raise InvalidSubscription("Expiration invalide")
    digest, encrypted = service.protect(user_id, info)
    values = dict(subscription_encrypted=encrypted, device_name=name, last_seen_at=now,
                  expires_at=expires_at, enabled=True)
    statement = insert(PushSubscription).values(user_id=user_id, endpoint_hash=digest, **values)
    device_id = db.scalar(statement.on_conflict_do_update(
        constraint="uq_push_subscription_endpoint", set_=values,
        where=(PushSubscription.user_id == user_id) & PushSubscription.revoked_at.is_(None),
    ).returning(PushSubscription.id))
    if device_id is None:
        raise InvalidSubscription("Renouvelle l’abonnement sur cet appareil")
    return device_id


def devices(db: Session, *, user_id: int):
    # Ne jamais sérialiser le modèle complet, même pour son propriétaire.
    device = PushSubscription
    return db.execute(select(
        device.id, device.device_name, device.enabled, device.created_at,
        device.last_seen_at, device.expires_at,
    ).where(device.user_id == user_id, device.revoked_at.is_(None))
        .order_by(device.last_seen_at.desc(), device.id)).mappings().all()


def unsubscribe(db: Session, *, user_id: int, device_id: int) -> bool:
    # La suppression efface aussi les envois associés, sans modifier la boîte interne.
    return db.scalar(delete(PushSubscription).where(
        PushSubscription.id == device_id, PushSubscription.user_id == user_id,
    ).returning(PushSubscription.id)) is not None
