"""Suivi privé du parcours de découverte, indépendant de la maison."""
import os
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from auth import get_current_user, get_db
from models import ShoppingList, UserReleaseDiscovery, Users
from notification_service import notify_release, read_release

router = APIRouter(prefix="/users/me/discovery", tags=["users"])
CurrentUser = Annotated[Users, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]
Status = Literal["seen", "paused", "completed"]


class DiscoveryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    status: Status
    step_id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    revision: int | None = Field(default=None, ge=1, le=2147483647)

    @model_validator(mode="after")
    def check_state(self):
        if self.status != "paused" and self.step_id is not None:
            raise ValueError("Seule une pause peut préciser une étape.")
        if (self.status == "seen") != (self.revision is None):
            raise ValueError("La révision est requise uniquement pour modifier une progression.")
        return self


class DiscoveryState(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    release_key: str
    status: Status
    step_id: str | None
    revision: int


def check_release(release_key: str, request: Request, response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    if release_key == "preview" and os.getenv("APP_RELEASE_STATUS", "").lower() in {"dev", "development", "local"}:
        return
    version = request.app.version.strip()
    if version.startswith(("v", "V")):
        version = version[1:]
    if (release_key != version or len(version) > 64
            or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version)
            or any(int(part) > 2**53 - 1 for part in version.split("."))):
        raise HTTPException(status_code=404, detail="Version indisponible.")


@router.get("/{release_key}", dependencies=[Depends(check_release)])
def read_discovery(release_key: str, user: CurrentUser, db: Database) -> DiscoveryState | None:
    record = db.get(UserReleaseDiscovery, (user.id, release_key))
    return DiscoveryState.model_validate(record) if record is not None else None


class Opening(BaseModel):
    opened: bool
    progress: DiscoveryState | None
    notified: bool = False


@router.post("/{release_key}/open", dependencies=[Depends(check_release)])
def open_discovery(release_key: str, user: CurrentUser, db: Database) -> Opening:
    """Réserver la première ouverture pour ce compte, même avec deux onglets concurrents."""
    if user.house_id is not None and db.scalar(select(ShoppingList.id).where(
        ShoppingList.house_id == user.house_id, ShoppingList.status == "in_progress",
    ).limit(1)) is not None:
        return Opening(opened=False, progress=None)

    created = db.scalar(insert(UserReleaseDiscovery).values(
        user_id=user.id, release_key=release_key, status="paused",
    ).on_conflict_do_nothing(index_elements=["user_id", "release_key"])
        .returning(UserReleaseDiscovery.user_id))
    state = read_discovery(release_key, user, db)
    if created is None:
        return Opening(opened=False, progress=state)

    notified = user.house_id is not None
    if notified:
        notify_release(db, user, release_key)
    db.commit()
    return Opening(opened=True, progress=state, notified=notified)


@router.put("/{release_key}", dependencies=[Depends(check_release)])
def save_discovery(release_key: str, update: DiscoveryUpdate, user: CurrentUser, db: Database) -> DiscoveryState:
    # Deux appareils peuvent ouvrir la page pour la première fois au même instant.
    if update.status == "seen":
        db.execute(insert(UserReleaseDiscovery).values(
            user_id=user.id, release_key=release_key, status="seen",
        ).on_conflict_do_nothing(index_elements=["user_id", "release_key"]))

    record = db.scalar(select(UserReleaseDiscovery).where(
        UserReleaseDiscovery.user_id == user.id,
        UserReleaseDiscovery.release_key == release_key,
    ).with_for_update().execution_options(populate_existing=True))
    if record is None:
        raise HTTPException(status_code=409, detail="Progression indisponible.")

    # Une réouverture, une relecture ou une requête répétée ne fait jamais régresser le suivi.
    state = DiscoveryState.model_validate(record)
    if (update.status != "seen" and state.status != "completed"
            and (state.status, state.step_id) != (update.status, update.step_id)):
        if update.revision != state.revision:
            raise HTTPException(status_code=409, detail="Progression modifiée sur un autre appareil.")
        record.status = update.status
        record.step_id = update.step_id
        record.revision = state.revision + 1
        record.updated_at = func.now()
        db.flush()
        state = DiscoveryState.model_validate(record)
    if user.house_id is not None and update.status in ("seen", "completed"):
        read_release(db, user, release_key)
    db.commit()
    return state
