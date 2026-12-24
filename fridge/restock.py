from notification_events import shopping_event
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func

from models import (Fridge, FridgeItem, FridgeMovement, FridgeProductPreference,
                    ShoppingListItem)
from shopping.list_versioning import increment_current_list_version
from shopping.preparation import active_list, fresh_list, lock_house


class Suggestion(BaseModel):
    remaining: int
    list_id: int | None
    status: Literal["preparation", "in_progress", "create", "existing"]
    units_per_package: int


class Restock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    movement_id: int = Field(gt=0)
    list_id: int | None = Field(gt=0)
    quantity: int = Field(gt=0, le=2147483647, strict=True)
    create_list: bool = False


def should_suggest(remaining, preference):
    if preference is None:
        return remaining == 0
    return preference.suggest_restock and remaining <= (preference.minimum_quantity or 0)


def suggestion(db, house_id, product_id, *, almost_empty=False):
    remaining = (db.query(func.sum(FridgeItem.quantity))
                 .join(Fridge, Fridge.id == FridgeItem.fridge_id)
                 .filter(Fridge.house_id == house_id, FridgeItem.product_id == product_id,
                         FridgeItem.archived_at.is_(None)).scalar() or 0)
    # Count reserves without withdrawing the container in use.
    if almost_empty:
        remaining = max(0, remaining - 1)
    pref = db.query(FridgeProductPreference).filter_by(house_id=house_id, product_id=product_id).first()
    if not should_suggest(remaining, pref):
        return None
    shopping = active_list(db, house_id)
    status = shopping.status if shopping else "create"
    if shopping and db.query(ShoppingListItem.id).filter_by(
        shopping_list_id=shopping.id, product_id=product_id
    ).first():
        status = "existing"
    return Suggestion(remaining=remaining, list_id=shopping.id if shopping else None,
                      status=status, units_per_package=pref.units_per_package if pref else 1)


def add_to_shopping(db, user, data: Restock):
    lock_house(db, user.house_id)
    event = db.query(FridgeMovement).filter(
        FridgeMovement.id == data.movement_id, FridgeMovement.house_id == user.house_id,
        FridgeMovement.user_id == user.id, FridgeMovement.action.in_(("consume", "discard", "state_change")),
    ).first()
    if not event or not event.product_id:
        raise HTTPException(404, "Sortie de stock introuvable.")
    if db.query(FridgeMovement.id).filter_by(reversed_movement_id=event.id).first():
        raise HTTPException(409, "Cette sortie de stock a été annulée.")
    low = event.action == "state_change"
    if low:
        state = event.new_state or {}
        lot = (db.query(FridgeItem).join(Fridge, Fridge.id == FridgeItem.fridge_id)
               .filter(Fridge.house_id == user.house_id, FridgeItem.id == event.fridge_item_id,
                       FridgeItem.product_id == event.product_id, FridgeItem.archived_at.is_(None))
               .with_for_update(of=FridgeItem).first())
        if (state.get("state") != "low" or (event.previous_state or {}).get("state") == "low"
                or not lot or lot.version != state.get("version")
                or lot.tracking_mode != "visual" or lot.consumption_state != "low"):
            raise HTTPException(409, "L’état du produit a changé. Vérifie le stock.")
    offer = suggestion(db, user.house_id, event.product_id, almost_empty=low)
    if not offer:
        raise HTTPException(409, "Le stock ou les préférences ont changé.")
    if offer.status == "existing":
        return {"added": False, "list_id": offer.list_id}
    if offer.list_id != data.list_id or (offer.list_id is None) != data.create_list:
        raise HTTPException(409, "La liste de courses a changé. Vérifie les courses en cours.")
    list_id = offer.list_id
    if list_id is None:
        shopping = fresh_list(db, user.house_id, exclude_product=event.product_id)
        list_id = shopping.id
        shopping_event(db, user, shopping)
    db.add(ShoppingListItem(product_id=event.product_id, shopping_list_id=list_id,
                            added_by_user_id=user.id, quantity=data.quantity, status="pending"))
    increment_current_list_version(db, shopping_list_id=list_id)
    db.commit()
    return {"added": True, "list_id": list_id}
