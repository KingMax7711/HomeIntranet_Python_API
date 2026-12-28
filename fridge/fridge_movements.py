from notification_events import cancel_stock_alert
from shopping.preparation import lock_house
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import aliased

from auth import get_current_user
from fridge.fridge_items import db_dependency
from fridge.movements import record, snapshot
from models import Fridge, FridgeItem, FridgeMovement as Movement, Users

router = APIRouter(prefix="/fridge_movements", tags=["fridge_movements"])
CurrentUser = Annotated[Users, Depends(get_current_user)]


def can_reverse(event, user, version, reversed_id):
    return (
        event.action in ("consume", "discard") and event.user_id == user.id
        and event.house_id == user.house_id and reversed_id is None
        and version is not None and version == event.new_state["version"]
    )


@router.get("/history")
def history(db: db_dependency, current_user: CurrentUser,
            before: int | None = Query(None, gt=0), limit: int = Query(30, ge=1, le=100)):
    reversal = aliased(Movement)
    query = (db.query(Movement, Users.first_name, FridgeItem.version, reversal.id)
             .outerjoin(Users, Users.id == Movement.user_id)
             .outerjoin(FridgeItem, FridgeItem.id == Movement.fridge_item_id)
             .outerjoin(reversal, reversal.reversed_movement_id == Movement.id)
             .filter(Movement.house_id == current_user.house_id))
    if before is not None:
        query = query.filter(Movement.id < before)
    rows = query.order_by(Movement.id.desc()).limit(limit + 1).all()
    return {
        "items": [
            dict(id=m.id, action=m.action, product=m.product_name, author=author,
                 created_at=m.created_at, delta=m.quantity_delta, previous=m.previous_state,
                 current=m.new_state, undone=reverse_id is not None,
                 can_undo=can_reverse(m, current_user, version, reverse_id))
            for m, author, version, reverse_id in rows[:limit]
        ],
        "before": rows[limit - 1][0].id if len(rows) > limit else None,
    }


@router.post("/undo/{movement_id}")
def undo(movement_id: int, db: db_dependency, current_user: CurrentUser):
    lock_house(db, current_user.house_id)
    event = db.query(Movement).filter_by(
        id=movement_id, house_id=current_user.house_id, user_id=current_user.id,
    ).filter(Movement.action.in_(("consume", "discard"))).first()
    if event is None:
        raise HTTPException(404, "Sortie introuvable.")
    # Include depleted lots. Serialize with edits, moves, consumption and other undo requests.
    lot = (db.query(FridgeItem).join(Fridge, Fridge.id == FridgeItem.fridge_id)
           .filter(FridgeItem.id == event.fridge_item_id, Fridge.house_id == current_user.house_id)
           .with_for_update(of=FridgeItem).first())
    reversal = db.query(Movement.id).filter_by(reversed_movement_id=event.id).first()
    if lot is None or not can_reverse(event, current_user, lot.version, reversal):
        raise HTTPException(409, "Cette sortie a déjà été annulée ou le lot a changé.")
    before = snapshot(db, lot)
    lot.quantity = event.previous_state["quantity"]
    lot.archived_at = None
    record(db, current_user, lot, "undo", before, event.id)
    cancel_stock_alert(db, event)
    result = {"fridge_id": lot.fridge_id, "quantity": lot.quantity}
    db.commit()
    return result
