"""Boîte de réception personnelle. La publication reste réservée au backend."""
import re
from datetime import datetime, time
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, StrictBool, StrictStr

import notification_service as service
from auth import db_dependency, get_current_user
from models import NotificationSchedule, Users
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


def preference_result(db, user_id, include_schedule):
    result = service.preferences(db, user_id)
    if include_schedule:
        value = db.scalar(select(NotificationSchedule.digest_time).where(
            NotificationSchedule.user_id == user_id))
        result["digest_time"] = (value or DEFAULT_TIME).strftime("%H:%M")
    return result


@router.get("/preferences")
def get_preferences(db: db_dependency, user: CurrentUser,
                    include_schedule: bool = False) -> dict[str, bool | str]:
    return preference_result(db, user.id, include_schedule)


@router.patch("/preferences")
def save_preferences(changes: dict[str, StrictBool | StrictStr], db: db_dependency,
                     user: CurrentUser, include_schedule: bool = False) -> dict[str, bool | str]:
    clock = changes.pop("digest_time", None)
    if clock is not None and (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)):
        raise HTTPException(422, "Heure attendue au format HH:MM")
    if changes or clock is None:
        try:
            service.update_preferences(db, user.id, changes)
        except ValueError as exc:
            raise HTTPException(422, "Préférences invalides") from exc
    if clock is not None:
        stmt = insert(NotificationSchedule).values(user_id=user.id, digest_time=time.fromisoformat(clock))
        db.execute(stmt.on_conflict_do_update(
            index_elements=[NotificationSchedule.user_id], set_={"digest_time": stmt.excluded.digest_time},
        ))
    result = preference_result(db, user.id, include_schedule or clock is not None)
    db.commit()
    return result


@router.get("")
def list_notifications(
    db: db_dependency, user: CurrentUser,
    unread_only: bool = False,
    module: Literal["fridge", "shopping", "house"] | None = None,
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
