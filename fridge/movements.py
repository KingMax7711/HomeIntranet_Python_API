"""All movement writes share the caller's stock transaction."""
from sqlalchemy.orm import Session

from models import Fridge, FridgeItem, FridgeMovement, Product, Users


def snapshot(db: Session, lot: FridgeItem) -> dict:
    fridge = db.get(Fridge, lot.fridge_id)
    return {
        "fridge_id": lot.fridge_id,
        "fridge_name": fridge.name,
        "quantity": lot.quantity,
        "version": lot.version,
        "mode": lot.tracking_mode,
        "state": lot.consumption_state,
        "expiration": lot.expiration_date.isoformat() if lot.expiration_date else None,
        "archived": lot.archived_at is not None,
    }


def record(db: Session, user: Users, lot: FridgeItem, action: str, before=None, reverse_id=None):
    # Flush first so new IDs and the optimistic lock version match persisted state.
    db.flush()
    after = None if action == "delete" else snapshot(db, lot)
    if before == after:
        return None
    delta = (after["quantity"] if after else 0) - (before["quantity"] if before else 0)
    movement = FridgeMovement(
        house_id=user.house_id, user_id=user.id, product_id=lot.product_id,
        product_name=db.get(Product, lot.product_id).name,
        fridge_item_id=None if action == "delete" else lot.id,
        action=action, quantity_delta=delta, previous_state=before, new_state=after,
        reversed_movement_id=reverse_id,
    )
    db.add(movement)
    return movement
