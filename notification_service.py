"""Notifications internes et push. L'appelant gère la transaction et les identités authentifiées."""
from datetime import timedelta

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from log import api_log
from notification_policy import PUSH_TTL, push_enabled
from push_queue import enqueue

from models import (
    Fridge, FridgeItem, Notification, NotificationPreference as Preference,
    NotificationRecipient as Recipient, ShoppingList, Users,
)

PREFERENCE_DEFAULTS = {
    "fridge.expiry": True,
    "fridge.expired": True,
    "fridge.item": False,
    "shopping.created": False,
    "shopping.started": True,
    "shopping.completed": True,
    "house.joined": True,
    "house.left": True,
    "display.toast": True,
}


def preferences(db: Session, user_id: int) -> dict[str, bool]:
    overrides = db.execute(select(Preference.type, Preference.enabled).where(
        Preference.user_id == user_id, Preference.type.in_(PREFERENCE_DEFAULTS.keys())
    ))
    return {**PREFERENCE_DEFAULTS, **dict(overrides.all())}


def update_preferences(db: Session, user_id: int, changes: dict[str, bool]):
    if not changes or any(key not in PREFERENCE_DEFAULTS or type(value) is not bool
                          for key, value in changes.items()):
        raise ValueError("Préférences invalides")
    stmt = pg_insert(Preference).values([
        {"user_id": user_id, "type": key, "enabled": changes[key]} for key in sorted(changes)
    ])
    db.execute(stmt.on_conflict_do_update(
        index_elements=[Preference.user_id, Preference.type],
        set_={"enabled": stmt.excluded.enabled},
    ))


TARGETS = {
    "house.left": "house.members",
    "shopping.created": "shopping.active",
    "shopping.started": "shopping.active",
    "house.joined": "house.members",
    "shopping.completed": "fridge.import",
    "fridge.expiry": "fridge.filtered",
    "fridge.expired": "fridge.filtered",
    "fridge.item": "fridge.details",
}


def _positive(value):
    return type(value) is int and value > 0


def _destination(db, house_id, kind, ids):
    if kind not in TARGETS or not all(map(_positive, ids)):
        raise ValueError("Destination invalide")
    if len(set(ids)) != len(ids):
        raise ValueError("Identifiants en double")
    if kind in ("house.joined", "house.left", "fridge.item") and not ids:
        return {}
    statuses = {"shopping.created": "preparation", "shopping.started": "in_progress",
                "shopping.completed": "completed"}
    if kind in statuses and len(ids) == 1:
        if db.scalar(select(ShoppingList.id).where(
            ShoppingList.house_id == house_id, ShoppingList.id == ids[0],
            ShoppingList.status == statuses[kind],
        )):
            return {"shopping_list_id": ids[0]}
    if kind in ("fridge.item", "fridge.expiry", "fridge.expired") and ids:
        found = db.scalars(select(FridgeItem.id).join(Fridge).where(
            Fridge.house_id == house_id, FridgeItem.id.in_(ids),
            FridgeItem.archived_at.is_(None),
        ))
        if set(found) == set(ids):
            return {"item_ids": list(ids)}
    raise ValueError("Destination inaccessible")


def publish(db: Session, *, house_id: int, kind: str, title: str, message: str,
            event_key: str, actor_id=None, recipient_ids=None, resource_ids=(), history=False,
            internal=True, push=True) -> int | None:
    """Réserver une clé stable par événement du foyer, ou par destinataire pour un résumé privé."""
    if not _positive(house_id) or not all(isinstance(s, str) and s.strip()
                                         for s in (title, message, event_key)):
        raise ValueError("Notification invalide")
    db.flush()
    payload = _destination(db, house_id, kind, tuple(resource_ids))
    target = TARGETS[kind]
    if kind == "shopping.completed" and history:
        target = "shopping.history"
    if kind == "fridge.item" and len(payload.get("item_ids", [])) != 1:
        target = "fridge.filtered" if payload else "fridge.home"
    members = dict(db.execute(select(Users.id, Preference.enabled).outerjoin(
        Preference, (Preference.user_id == Users.id) & (Preference.type == kind)
    ).where(Users.house_id == house_id)).all())
    if actor_id is not None and (not _positive(actor_id) or actor_id not in members):
        raise ValueError("Auteur hors foyer")
    requested = list(members) if recipient_ids is None else list(recipient_ids)
    if any(not _positive(uid) or uid not in members for uid in requested):
        raise ValueError("Destinataire hors foyer")
    audience = set(requested) - {actor_id}
    recipients = {uid for uid in audience if internal and (
        members[uid] if members[uid] is not None else PREFERENCE_DEFAULTS[kind]
    )}
    queue_push = push and push_enabled() and kind in PUSH_TTL
    if not audience or not (recipients or queue_push):
        return None
    notification_id = db.scalar(pg_insert(Notification).values(
        house_id=house_id, actor_id=actor_id, module=kind.split(".")[0], type=kind,
        title=title.strip(), message=message.strip(), event_key=event_key,
        target=target, payload=payload,
    ).on_conflict_do_nothing(constraint="uq_notifications_house_event").returning(Notification.id))
    if notification_id is None:
        return None
    if recipients:
        db.execute(insert(Recipient), [
            {"notification_id": notification_id, "user_id": uid} for uid in recipients
        ])
    queued = 0
    if queue_push:
        try:
            # Un incident SQL propre à la file ne doit pas faire échouer l'action du foyer.
            with db.begin_nested():
                queued = enqueue(db, notification_id=notification_id, user_ids=audience, ttl=PUSH_TTL[kind])
        except SQLAlchemyError as exc:
            api_log("push.enqueue.failed", level="ERROR", data={"error": type(exc).__name__})
    if not recipients and not queued:
        db.execute(delete(Notification).where(Notification.id == notification_id))
        return None
    return notification_id


def notify_release(db: Session, user: Users, release_key: str):
    """Annonce personnelle liée au foyer courant, sans envoi dans la file push."""
    preview = release_key == "preview"
    notification_id = db.scalar(pg_insert(Notification).values(
        house_id=user.house_id, type="release.published", module="release",
        event_key=f"release:{release_key}:{user.id}",
        title="Du nouveau dans NestBoard",
        message="Aperçu de la prochaine version." if preview else f"Découvre les nouveautés de la version {release_key}.",
        target="release.notes",
        payload={} if preview else {"version": [int(n) for n in release_key.split(".")]},
    ).on_conflict_do_nothing(constraint="uq_notifications_house_event").returning(Notification.id))
    if notification_id is not None:
        db.execute(insert(Recipient).values(notification_id=notification_id, user_id=user.id))


def read_release(db: Session, user: Users, release_key: str):
    notification_id = select(Notification.id).where(
        Notification.house_id == user.house_id,
        Notification.type == "release.published",
        Notification.event_key == f"release:{release_key}:{user.id}",
    )
    db.execute(update(Recipient).where(
        Recipient.user_id == user.id, Recipient.notification_id.in_(notification_id),
        Recipient.read_at.is_(None), Recipient.dismissed_at.is_(None),
    ).values(read_at=func.now()))


def _visible(user_id):
    house = select(Users.house_id).where(Users.id == user_id).scalar_subquery()
    return (
        Recipient.user_id == user_id,
        Recipient.dismissed_at.is_(None),
        Recipient.notification_id.in_(select(Notification.id).where(
            Notification.house_id == house,
            Notification.created_at >= func.now() - timedelta(days=90),
        )),
    )


def inbox(db: Session, user_id: int, *, unread_only=False, offset=0, limit=30, lookahead=False, module=None):
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Pagination invalide")
    query = select(Notification, Recipient.read_at).join(Recipient).where(*_visible(user_id))
    if module is not None:
        query = query.where(Notification.module == module)
    if unread_only:
        query = query.where(Recipient.read_at.is_(None))
    return db.execute(query.order_by(Notification.created_at.desc(), Notification.id.desc())
                      .offset(offset).limit(limit + int(lookahead))).all()


def inbox_summary(db: Session, user_id: int):
    toast = select(Preference.enabled).where(
        Preference.user_id == user_id, Preference.type == "display.toast"
    ).scalar_subquery()
    return db.execute(select(
        func.count().filter(Recipient.read_at.is_(None)).label("unread_count"),
        func.max(Recipient.notification_id).label("latest_id"),
        func.max(Recipient.notification_id).filter(Recipient.read_at.is_(None)).label("latest_unread_id"),
        func.coalesce(toast, PREFERENCE_DEFAULTS["display.toast"]).label("toast_enabled"),
    ).where(*_visible(user_id))).mappings().one()


def unread_count(db: Session, user_id: int) -> int:
    return inbox_summary(db, user_id)["unread_count"]


def mark_read(db: Session, user_id: int, notification_id: int) -> bool:
    return bool(db.execute(update(Recipient).where(
        *_visible(user_id), Recipient.notification_id == notification_id,
    ).values(read_at=func.coalesce(Recipient.read_at, func.now()))).rowcount)


def mark_unread(db: Session, user_id: int, notification_id: int) -> bool:
    return bool(db.execute(update(Recipient).where(
        *_visible(user_id), Recipient.notification_id == notification_id,
    ).values(read_at=None)).rowcount)


def mark_all_read(db: Session, user_id: int) -> int:
    return db.execute(update(Recipient).where(
        *_visible(user_id), Recipient.read_at.is_(None),
    ).values(read_at=func.now())).rowcount


def dismiss(db: Session, user_id: int, notification_id: int) -> bool:
    return bool(db.execute(update(Recipient).where(
        *_visible(user_id), Recipient.notification_id == notification_id,
    ).values(dismissed_at=func.now())).rowcount)


def purge_expired(db: Session) -> int:
    return db.execute(delete(Notification).where(
        Notification.created_at < func.now() - timedelta(days=90)
    )).rowcount
