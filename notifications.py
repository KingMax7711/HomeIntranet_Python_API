"""Boîte de réception personnelle. La publication reste réservée au backend."""
import re
from datetime import datetime, time, timedelta
from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, StrictBool, StrictStr

import notification_service as service
from auth import db_dependency, get_current_user
from models import (Notification, NotificationRecipient, NotificationSchedule, PushDelivery,
                    PushPreference, PushSettings, Users)
from notification_scheduler import DEFAULT_TIME


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/notifications", tags=["notifications"], dependencies=[Depends(private_response)]
)
CurrentUser = Annotated[Users, Depends(get_current_user)]
NotificationId = Annotated[int, Path(gt=0, le=2147483647)]


class InboxItem(BaseModel):
    id: int
    module: str
    type: str
    title: str
    message: str
    target: str | None
    payload: dict[str, int | list[int]]
    created_at: datetime
    read_at: datetime | None


class UnreadCount(BaseModel):
    unread_count: int
    latest_id: int | None
    latest_unread_id: int | None
    toast_enabled: bool


class InboxPage(UnreadCount):
    items: list[InboxItem]
    has_more: bool


class ReadResult(BaseModel):
    updated: int


PUSH_EVENTS = {"push." + kind: kind for kind in service.TARGETS}
PUSH_FLAGS = {"quiet_enabled", "hide_content"}
PUSH_TIMES = {"quiet_start", "quiet_end"}


def preference_result(db, user_id, include_schedule, include_push=False):
    result = service.preferences(db, user_id)
    if include_schedule:
        value = db.scalar(select(NotificationSchedule.digest_time).where(
            NotificationSchedule.user_id == user_id))
        result["digest_time"] = (value or DEFAULT_TIME).strftime("%H:%M")
    if include_push:
        prefs = dict(db.execute(select(PushPreference.type, PushPreference.enabled).where(
            PushPreference.user_id == user_id)).all())
        result.update({key: prefs.get(kind, False) for key, kind in PUSH_EVENTS.items()})
        settings = db.get(PushSettings, user_id, populate_existing=True)
        result.update(
            quiet_enabled=settings.quiet_enabled if settings else False,
            hide_content=settings.hide_content if settings else True,
            quiet_start=settings.quiet_start.strftime("%H:%M") if settings else "22:00",
            quiet_end=settings.quiet_end.strftime("%H:%M") if settings else "07:30",
        )
    return result


@router.get("/preferences")
def get_preferences(db: db_dependency, user: CurrentUser,
                    include_schedule: bool = False, include_push: bool = False) -> dict[str, bool | str]:
    return preference_result(db, user.id, include_schedule, include_push)


@router.patch("/preferences")
def save_preferences(changes: dict[str, StrictBool | StrictStr], db: db_dependency,
                     user: CurrentUser, include_schedule: bool = False,
                     include_push: bool = False) -> dict[str, bool | str]:
    if not changes:
        raise HTTPException(422, "Aucune préférence")
    push = {}
    settings = {}
    if include_push:
        for key in changes.keys() & (PUSH_FLAGS | PUSH_EVENTS.keys()):
            value = changes.pop(key)
            if type(value) is not bool:
                raise HTTPException(422, "Préférence invalide")
            if key in PUSH_FLAGS:
                settings[key] = value
            else:
                push[PUSH_EVENTS[key]] = value
        # La plage est modifiée d'un seul bloc, y compris si elle traverse minuit.
        if changes.keys() & PUSH_TIMES:
            for key in PUSH_TIMES:
                value = changes.pop(key, None)
                if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
                    raise HTTPException(422, "Plage horaire invalide")
                settings[key] = time.fromisoformat(value)
            if settings["quiet_start"] == settings["quiet_end"]:
                raise HTTPException(422, "Les deux heures doivent être différentes")
    clock = changes.pop("digest_time", None)
    if clock is not None and (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)):
        raise HTTPException(422, "Heure attendue au format HH:MM")
    if changes:
        try:
            service.update_preferences(db, user.id, changes)
        except ValueError as exc:
            raise HTTPException(422, "Préférences invalides") from exc
    if clock is not None:
        stmt = insert(NotificationSchedule).values(user_id=user.id, digest_time=time.fromisoformat(clock))
        db.execute(stmt.on_conflict_do_update(
            index_elements=[NotificationSchedule.user_id], set_={"digest_time": stmt.excluded.digest_time},
        ))
    if push:
        stmt = insert(PushPreference).values([
            dict(user_id=user.id, type=kind, enabled=push[kind]) for kind in sorted(push)
        ])
        db.execute(stmt.on_conflict_do_update(
            index_elements=[PushPreference.user_id, PushPreference.type], set_={"enabled": stmt.excluded.enabled},
        ))
    if settings:
        stmt = insert(PushSettings).values(user_id=user.id, **settings)
        db.execute(stmt.on_conflict_do_update(index_elements=[PushSettings.user_id], set_=settings))
    result = preference_result(db, user.id, include_schedule or clock is not None, include_push)
    db.commit()
    return result


@router.get("")
def list_notifications(
    db: db_dependency, user: CurrentUser,
    unread_only: bool = False,
    module: Literal["fridge", "shopping", "house", "release"] | None = None,
    offset: Annotated[int, Query(ge=0, le=2147483647)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> InboxPage:
    rows = service.inbox(db, user.id, unread_only=unread_only, offset=offset,
                         limit=limit, lookahead=True, module=module)
    return InboxPage(
        items=[
            InboxItem(id=n.id, module=n.module, type=n.type, title=n.title, message=n.message,
                      target=n.target, payload=n.payload, created_at=n.created_at, read_at=read_at)
            for n, read_at in rows[:limit]
        ],
        has_more=len(rows) > limit,
        **service.inbox_summary(db, user.id),
    )


@router.get("/push/{delivery_id}/destination")
def push_destination(delivery_id: NotificationId, db: db_dependency, user: CurrentUser):
    row = db.execute(select(Notification, NotificationRecipient)
                     .join(PushDelivery, PushDelivery.notification_id == Notification.id)
                     .outerjoin(NotificationRecipient, and_(
                         NotificationRecipient.notification_id == Notification.id,
                         NotificationRecipient.user_id == user.id))
                     .where(PushDelivery.id == delivery_id, PushDelivery.user_id == user.id,
                            PushDelivery.status.in_(("sending", "accepted")),
                            Notification.house_id == user.house_id,
                            Notification.created_at >= func.now() - timedelta(days=90),
                            NotificationRecipient.dismissed_at.is_(None))).first()
    if not row:
        raise HTTPException(404, "Notification introuvable")
    item, recipient = row
    return {"target": item.target, "payload": item.payload,
            "unreadId": item.id if recipient and not recipient.read_at else None}


@router.get("/unread-count")
def unread_count(db: db_dependency, user: CurrentUser) -> UnreadCount:
    return UnreadCount(**service.inbox_summary(db, user.id))


@router.patch("/read-all")
def read_all(db: db_dependency, user: CurrentUser) -> ReadResult:
    updated = service.mark_all_read(db, user.id)
    db.commit()
    return ReadResult(updated=updated)


@router.patch("/{notification_id}/read", status_code=204)
def read_notification(notification_id: NotificationId, db: db_dependency, user: CurrentUser):
    if not service.mark_read(db, user.id, notification_id):
        raise HTTPException(404, "Notification introuvable")
    db.commit()


@router.patch("/{notification_id}/unread", status_code=204)
def unread_notification(notification_id: NotificationId, db: db_dependency, user: CurrentUser):
    if not service.mark_unread(db, user.id, notification_id):
        raise HTTPException(404, "Notification introuvable")
    db.commit()


@router.delete("/{notification_id}", status_code=204)
def dismiss_notification(notification_id: NotificationId, db: db_dependency, user: CurrentUser):
    """Masquer cette notification uniquement pour le membre connecté."""
    if not service.dismiss(db, user.id, notification_id):
        raise HTTPException(404, "Notification introuvable")
    db.commit()
