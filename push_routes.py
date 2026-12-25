"""Gestion du canal Web Push personnel. Aucune diffusion collective ici."""
from datetime import datetime, timezone
from threading import Lock
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import delete, select, update

from auth import db_dependency
from models import PushSubscription
from notifications import CurrentUser, private_response
from push_service import InvalidSubscription, PushConfigurationError, PushService
import push_subscriptions as subscriptions


class PrivatePushRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI inclut sinon les valeurs reçues, parfois l'abonnement entier.
                raise HTTPException(422, "Requête push invalide",
                                    headers={"Cache-Control": "private, no-store"}) from None

        return handle


router = APIRouter(prefix="/notifications/push", tags=["push"], route_class=PrivatePushRoute,
                   dependencies=[Depends(private_response)])


class Keys(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auth: str = Field(max_length=90)
    p256dh: str = Field(max_length=90)


class Subscription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = Field(max_length=4096)
    keys: Keys
    expirationTime: int | None = Field(default=None, ge=0, le=253402300799000, strict=True)


class NewDevice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subscription: Subscription
    device_name: str = Field(min_length=1, max_length=80)


def configured():
    try:
        return PushService.from_env()
    except PushConfigurationError:
        raise HTTPException(503, "Configuration push indisponible") from None


def enabled():
    service = configured()
    if not service:
        raise HTTPException(503, "Notifications push désactivées")
    return service


Service = Annotated[PushService, Depends(enabled)]


@router.get("/config")
def config(user: CurrentUser):
    service = configured()
    return {"enabled": bool(service), "public_key": service.public_key if service else None}


@router.get("/subscriptions")
def devices(user: CurrentUser, db: db_dependency):
    return subscriptions.devices(db, user_id=user.id)


class DeviceChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_name: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: StrictBool | None = None


@router.patch("/subscriptions/{device_id}", status_code=204)
def change_device(device_id: int, body: DeviceChange, user: CurrentUser, db: db_dependency):
    changes = body.model_dump(exclude_unset=True)
    if not changes or None in changes.values():
        raise HTTPException(422, "Modification invalide")
    if "device_name" in changes:
        name = changes["device_name"].strip()
        if not name or not name.isprintable():
            raise HTTPException(422, "Nom invalide")
        changes["device_name"] = name
    if not 0 < device_id <= 2147483647 or not db.scalar(update(PushSubscription).where(
        PushSubscription.id == device_id, PushSubscription.user_id == user.id,
        PushSubscription.revoked_at.is_(None),
    ).values(**changes).returning(PushSubscription.id)):
        raise HTTPException(404, "Appareil introuvable")
    db.commit()


@router.post("/subscriptions")
def register(body: NewDevice, user: CurrentUser, db: db_dependency, service: Service):
    sub = body.subscription
    try:
        expires = (datetime.fromtimestamp(sub.expirationTime / 1000, timezone.utc)
                   if sub.expirationTime is not None else None)
        device_id = subscriptions.subscribe(db, service, user_id=user.id, info=sub.model_dump(),
                                            device_name=body.device_name, expires_at=expires)
        db.commit()
        return {"id": device_id}
    except InvalidSubscription as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None


@router.delete("/subscriptions/{device_id}", status_code=204)
def remove(device_id: int, user: CurrentUser, db: db_dependency):
    if not 0 < device_id <= 2147483647 or not subscriptions.unsubscribe(db, user_id=user.id, device_id=device_id):
        raise HTTPException(404, "Appareil introuvable")
    db.commit()


def current_device(sub, user_id, db, service):
    try:
        digest, _ = service.protect(user_id, sub.model_dump())
    except InvalidSubscription:
        raise HTTPException(422, "Abonnement invalide") from None
    return db.scalar(select(PushSubscription).where(
        PushSubscription.user_id == user_id, PushSubscription.endpoint_hash == digest,
        PushSubscription.revoked_at.is_(None),
    ))


@router.post("/current")
def current(sub: Subscription, user: CurrentUser, db: db_dependency, service: Service):
    device = current_device(sub, user.id, db, service)
    return {"id": device.id if device else None, "enabled": bool(device and device.enabled)}


# Limite par compte dans ce processus, indépendante du nombre d’appareils.
_tests: dict[int, float] = {}
_lock = Lock()


def limit_test(uid):
    with _lock:
        now = monotonic()
        for key in [key for key, until in _tests.items() if until <= now]:
            del _tests[key]
        if uid in _tests:
            raise HTTPException(429, "Attends 30 secondes avant un autre test", headers={"Retry-After": "30"})
        _tests[uid] = now + 30


@router.post("/test")
def test_push(sub: Subscription, user: CurrentUser, db: db_dependency, service: Service):
    uid = user.id
    device = current_device(sub, uid, db, service)
    if not device:
        raise HTTPException(404, "Appareil non abonné")
    if not device.enabled:
        raise HTTPException(409, "Appareil en pause")
    limit_test(uid)
    db.expunge(device)
    db.commit()  # Terminer la lecture avant l’appel réseau synchrone.
    result = service.send(device, user_id=uid, ttl=120, test=True)
    if result.status == "accepted":
        return {"status": "accepted"}
    if result.status == "gone":
        # Ne pas retirer un abonnement renouvelé pendant l’envoi.
        db.execute(delete(PushSubscription).where(
            PushSubscription.id == device.id, PushSubscription.user_id == uid,
            PushSubscription.last_seen_at == device.last_seen_at,
        ))
        db.commit()
        raise HTTPException(410, "Abonnement expiré")
    raise HTTPException(503 if result.status == "retry" else 502, "Envoi du test impossible")
