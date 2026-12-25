"""Planificateur local à FastAPI. PostgreSQL arbitre les instances et le jour civil."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import SessionLocal
from log import api_log
from models import (Fridge, FridgeItem, NotificationDelivery as Delivery,
                    NotificationSchedule as Schedule, Product, PushPreference, SchedulerRun as Run, Users)
from notification_policy import ZONE, push_enabled
from notification_service import preferences, publish, purge_expired

DEFAULT_TIME = time(8)
INTERVAL = 30


def schedule_available(db):
    return db.scalar(text("SELECT to_regclass('notification_schedules') IS NOT NULL"))


def local_clock(db, instant):
    if instant.utcoffset() is None:
        raise ValueError("Instant sans fuseau")
    return db.scalar(select(func.timezone(ZONE, instant)))


def digest(db, user_id, house_id, day):
    prefs = preferences(db, user_id)
    kinds = ("fridge.expiry", "fridge.expired")
    push_kinds = set(db.scalars(select(PushPreference.type).where(
        PushPreference.user_id == user_id, PushPreference.enabled.is_(True),
        PushPreference.type.in_(kinds),
    ))) if push_enabled() else set()
    if not push_kinds and not any(prefs[key] for key in kinds):
        return
    lots = db.execute(select(FridgeItem.id, Product.name, FridgeItem.expiration_date)
                      .select_from(FridgeItem).join(Fridge).join(Product)
                      .where(Fridge.house_id == house_id, Product.house_id == house_id, FridgeItem.archived_at.is_(None),
                             FridgeItem.quantity > 0, FridgeItem.expiration_date <= day + timedelta(days=3))
                      .order_by(FridgeItem.expiration_date, FridgeItem.id)
                      .with_for_update(read=True, of=FridgeItem)).all()
    if not lots:
        return
    delivered = set(db.execute(select(Delivery.fridge_item_id, Delivery.expiration_date, Delivery.urgency)
                               .where(Delivery.user_id == user_id,
                                      Delivery.fridge_item_id.in_([lot.id for lot in lots]))).tuples())
    entries = {}
    internal_ids, push_ids = [], []
    for lot_id, name, expiry in lots:
        days = (expiry - day).days
        urgency = "expired" if days < 0 else "today" if days == 0 else "soon"
        key = "fridge.expired" if days < 0 else "fridge.expiry"
        if (lot_id, expiry, urgency) in delivered:
            continue
        if prefs[key]:
            internal_ids.append(lot_id)
        if key in push_kinds:
            push_ids.append(lot_id)
        when = ("date dépassée" if days < 0 else "aujourd’hui" if days == 0 else
                "demain" if days == 1 else f"dans {days} jours")
        label = " ".join((name or "").split()) or "Produit sans nom"
        entries[lot_id] = (key, (expiry, label, when), dict(
            user_id=user_id, fridge_item_id=lot_id, expiration_date=expiry, urgency=urgency,
        ))

    # Un seul récapitulatif par canal. Partager la notification quand les lots coïncident
    # permet d'annuler un push en attente dès que le récapitulatif interne a été lu.
    recorded = set()

    def publish_digest(ids, *, internal, push):
        if not ids:
            return
        groups = {}
        for i in ids:
            group = entries[i][1]
            groups[group] = groups.get(group, 0) + 1
        lines = []
        for (_, name, when), count in list(groups.items())[:4]:
            label = name if len(name) <= 42 else name[:41] + "…"
            lots = f" ({count} lots)" if count > 1 else ""
            lines.append(f"{label}{lots} · {when}")
        message = " / ".join(lines)
        remaining = len(ids) - sum(list(groups.values())[:4])
        if remaining:
            message += f" (+{remaining} lot{'s' if remaining > 1 else ''})"
        suffix = "" if internal else ":push"
        if entries[ids[0]][0] != entries[ids[-1]][0]:
            suffix += ":mixed"
        alert = publish(db, house_id=house_id, recipient_ids=[user_id],
                        kind=entries[ids[-1]][0], title="Le point sur ton frigo", message=message,
                        resource_ids=ids, event_key=f"digest:{user_id}:{day}{suffix}",
                        internal=internal, push=push)
        if alert is not None:
            recorded.update(ids)

    publish_digest(internal_ids, internal=True, push=internal_ids == push_ids)
    if push_ids != internal_ids:
        publish_digest(push_ids, internal=False, push=True)
    if recorded:
        db.execute(insert(Delivery), [entries[i][2] for i in sorted(recorded)])


def cleanup(db, day):
    purge_expired(db)
    db.execute(delete(Run).where(Run.run_date < day - timedelta(days=90)))
    # Les lots actifs gardent leur mémoire même quand le message a été purgé.
    db.execute(delete(Delivery).where(Delivery.fridge_item_id.in_(
        select(FridgeItem.id).where(FridgeItem.archived_at < func.now() - timedelta(days=90))
    )))


def run_once(db, job, day, operation, *args):
    # La réservation et les effets sont validés ensemble. Un arrêt brutal libère le travail.
    stmt = pg_insert(Run).values(job_name=job, run_date=day)
    claimed = db.scalar(stmt.on_conflict_do_update(
        index_elements=[Run.job_name, Run.run_date], where=Run.status == "failed",
        set_={"status": "running", "started_at": func.now(), "finished_at": None, "error_code": None},
    ).returning(Run.job_name))
    if not claimed:
        return
    error = None
    try:
        with db.begin_nested():
            operation(db, *args, day)
    except Exception as exc:
        error = type(exc).__name__[:100]
        api_log("scheduler.job.failed", level="ERROR", data={"error": error})
    db.execute(update(Run).where(Run.job_name == job, Run.run_date == day).values(
        status="failed" if error else "completed", error_code=error, finished_at=func.now()))


def tick(db, instant):
    if not schedule_available(db):
        return
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(4109, 901)")):
        return
    now = local_clock(db, instant)
    day = now.date()
    done = set(db.scalars(select(Run.job_name).where(Run.run_date == day, Run.status == "completed")))
    if "cleanup" not in done:
        run_once(db, "cleanup", day, cleanup)
    due = db.execute(select(Users.id, Users.house_id)
                     .outerjoin(Schedule, Schedule.user_id == Users.id)
                     .where(Users.house_id.is_not(None),
                            func.coalesce(Schedule.digest_time, DEFAULT_TIME) <= now.time())
                     .order_by(Users.id)).all()
    for user_id, house_id in due:
        job = f"fridge:{user_id}"
        if job not in done:
            run_once(db, job, day, digest, user_id, house_id)


def run_cycle():
    with SessionLocal.begin() as db:
        db.execute(text("SET LOCAL lock_timeout = '3s'"))
        db.execute(text("SET LOCAL statement_timeout = '15s'"))
        tick(db, datetime.now(timezone.utc))


async def loop(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(run_cycle)
        except Exception as exc:
            api_log("scheduler.cycle.failed", level="ERROR", data={"error": type(exc).__name__})
        try:
            await asyncio.wait_for(stop.wait(), timeout=INTERVAL)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def scheduler():
    stop = asyncio.Event()
    task = asyncio.create_task(loop(stop), name="nestboard-notifications")
    try:
        yield
    finally:
        stop.set()
        await task
