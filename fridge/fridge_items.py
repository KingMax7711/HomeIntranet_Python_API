from notification_events import low_stock
from fridge.restock import Restock, Suggestion, add_to_shopping, suggestion
from shopping.preparation import lock_house
from fridge.movements import record, snapshot
from fridge.lots import LotFields, Mode, Consume, ChangeState, active_lot, initialize_lot, change_state, consume
from datetime import date
from fastapi import APIRouter, HTTPException, Depends, status, Request
from database import SessionLocal
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from models import FridgeProductPreference
from models import House, Users, Fridge, FridgeItem
from typing import List, Annotated
from pydantic import BaseModel, Field
from auth import get_current_user
from shopping.shopping_list_globals import ProductInline, _resolve_or_create_product_id

def connection_required(current_user: Annotated[Users, Depends(get_current_user)]):
    if not current_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
    return current_user

router = APIRouter(
    prefix="/fridge_items",
    tags=["fridge_items"], 
    dependencies=[Depends(connection_required)]
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

class FridgeItemBase(LotFields):
    id: int 
    product_id: int
    fridge_id: int
    quantity: int
    expiration_date: date | None = None
    source: str | None = None
    comment: str | None = None

class FridgeItemCreate(BaseModel):
    tracking_mode: Mode | None = None
    product: int | ProductInline
    fridge_id: int
    quantity: int = Field(default=1, gt=0)
    expiration_date: date | None = None
    source: str | None = None
    comment: str | None = None

class ManualItemCreate(FridgeItemCreate):
    remember: bool = False


class FridgeItemUpdate(BaseModel):
    version: int | None = Field(default=None, gt=0)
    tracking_mode: Mode | None = None
    fridge_id: int | None = None
    quantity: int | None = Field(default=None, gt=0)
    expiration_date: date | None = None
    source: str | None = None
    comment: str | None = None

@router.post("/create", response_model=FridgeItemBase)
async def create_fridge_item(fridge_item: ManualItemCreate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    fridge = db.query(Fridge).filter(Fridge.id == fridge_item.fridge_id).first()
    if not fridge:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fridge not found")
    if fridge.house_id != current_user.house_id: #type: ignore
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You don't have access to this fridge")
    
    product_id = _resolve_or_create_product_id(db, current_user.house_id, fridge_item.product)
    
    new_fridge_item = FridgeItem(
        product_id=product_id,
        fridge_id=fridge_item.fridge_id,
        quantity=fridge_item.quantity,
        added_at=date.today(),
        expiration_date=fridge_item.expiration_date,
        source=fridge_item.source,
        comment=fridge_item.comment
    )
    initialize_lot(db, current_user.house_id, new_fridge_item, fridge_item.tracking_mode)
    db.add(new_fridge_item)
    movement = record(db, current_user, new_fridge_item, "add")
    # Keep manual lot sizes independent from the number of units per shopping package.
    movement.new_state = {**movement.new_state, "remember_manual": fridge_item.remember}
    if fridge_item.remember:
        # A manual quantity is a lot size, not a package size.
        values = dict(default_fridge_id=fridge.id, tracking_mode=new_fridge_item.tracking_mode)
        stmt = insert(FridgeProductPreference).values(
            house_id=current_user.house_id, product_id=product_id, **values)
        db.execute(stmt.on_conflict_do_update(
            constraint="uq_fridge_preference_house_product",
            set_={**values, "updated_at": func.now()},
        ))
    db.commit()
    db.refresh(new_fridge_item)
    return new_fridge_item

@router.post("/update/{fridge_item_id}", response_model=FridgeItemBase)
async def update_fridge_item(fridge_item_id: int, fridge_item_update: FridgeItemUpdate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    if fridge_item_update.quantity is not None:
        lock_house(db, current_user.house_id)
    fridge_item = active_lot(db, current_user.house_id, fridge_item_id, fridge_item_update.version)
    before = snapshot(db, fridge_item)
    if fridge_item_update.fridge_id is not None:
        new_fridge = db.query(Fridge).filter(Fridge.id == fridge_item_update.fridge_id).first()
        if not new_fridge:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="New fridge not found")
        if new_fridge.house_id != current_user.house_id: #type: ignore
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You don't have access to the new fridge")
        fridge_item.fridge_id = fridge_item_update.fridge_id # type: ignore
    
    mode = fridge_item_update.tracking_mode
    if mode is not None and mode != fridge_item.tracking_mode:
        if fridge_item.consumption_state in ("opened", "low"):
            raise HTTPException(409, "Set the container to full before changing tracking mode")
        initialize_lot(db, current_user.house_id, fridge_item, mode)
    if fridge_item_update.quantity is not None:
        if fridge_item.consumption_state in ("opened", "low") and fridge_item_update.quantity != 1:
            raise HTTPException(409, "An opened container must stay separate")
        fridge_item.quantity = fridge_item_update.quantity # type: ignore
    if fridge_item_update.source is not None:
        fridge_item.source = fridge_item_update.source # type: ignore
    # Explicit null clears a field. Omitted fields keep their current value.
    if "comment" in fridge_item_update.model_fields_set:
        fridge_item.comment = fridge_item_update.comment  # type: ignore
    if "expiration_date" in fridge_item_update.model_fields_set:
        fridge_item.expiration_date = fridge_item_update.expiration_date  # type: ignore

    action = "move" if before["fridge_id"] != fridge_item.fridge_id else "update"
    movement = record(db, current_user, fridge_item, action, before)
    if movement and movement.quantity_delta < 0:
        low_stock(db, current_user, movement)
    db.commit()
    db.refresh(fridge_item)
    return fridge_item

@router.post('/move/{fridge_item_id}', response_model=FridgeItemBase)
async def move_fridge_item(fridge_item_id: int, new_fridge_id: int, db: db_dependency, current_user: Users = Depends(get_current_user), version: int | None = None):
    fridge_item = active_lot(db, current_user.house_id, fridge_item_id, version)
    new_fridge = db.query(Fridge).filter(Fridge.id == new_fridge_id).first()
    if not new_fridge:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="New fridge not found")
    if new_fridge.house_id != current_user.house_id: #type: ignore
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You don't have access to the new fridge")

    before = snapshot(db, fridge_item)
    fridge_item.fridge_id = new_fridge_id #type: ignore
    record(db, current_user, fridge_item, "move", before)
    db.commit()
    db.refresh(fridge_item)
    return fridge_item

@router.delete("/{fridge_item_id}")
async def delete_fridge_item(fridge_item_id: int, db: db_dependency, current_user: Users = Depends(get_current_user), version: int | None = None):
    lock_house(db, current_user.house_id)
    fridge_item = active_lot(db, current_user.house_id, fridge_item_id, version)
    movement = record(db, current_user, fridge_item, "delete", snapshot(db, fridge_item))
    db.delete(fridge_item)
    low_stock(db, current_user, movement)
    db.commit()
    return {"detail": "Fridge item deleted successfully"}

@router.post("/massive_create", response_model=List[FridgeItemBase])
async def massive_create_fridge_items(fridge_items: List[FridgeItemCreate], db: db_dependency, current_user: Users = Depends(get_current_user)):
    # Old clients do not include purchase IDs and cannot safely deduplicate.
    if any(item.source in ("auto", "shopping_list") for item in fridge_items):
        raise HTTPException(409, "Actualise NestBoard pour utiliser le nouvel import.")
    fridge_ids = {item.fridge_id for item in fridge_items}
    allowed = db.query(Fridge.id).filter(
        Fridge.id.in_(fridge_ids), Fridge.house_id == current_user.house_id
    ).all()
    if {row.id for row in allowed} != fridge_ids:
        raise HTTPException(status_code=404, detail="Fridge not found")

    created_items = []
    try:
        for item in fridge_items:
            product_id = _resolve_or_create_product_id(db, current_user.house_id, item.product)
            entry = FridgeItem(
                product_id=product_id,
                fridge_id=item.fridge_id,
                quantity=item.quantity,
                added_at=date.today(),
                expiration_date=item.expiration_date,
                source=item.source,
                comment=item.comment,
            )
            initialize_lot(db, current_user.house_id, entry, item.tracking_mode)
            db.add(entry)
            created_items.append(entry)
        db.flush()
        for entry in created_items:
            record(db, current_user, entry, "add")
        result = [FridgeItemBase.model_validate(entry, from_attributes=True) for entry in created_items]
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


class StateResult(FridgeItemBase):
    movement_id: int | None = None
    restock: Suggestion | None = None


@router.post("/change_state/{fridge_item_id}", response_model=StateResult)
def set_state(fridge_item_id: int, data: ChangeState, db: db_dependency,
              current_user: Users = Depends(get_current_user)):
    lock_house(db, current_user.house_id)
    lot = active_lot(db, current_user.house_id, fridge_item_id, data.version)
    before = snapshot(db, lot)
    changed = change_state(db, lot, data.consumption_state)
    db.flush()
    if changed is not lot:
        # Splitting off one container changes neither total stock nor consumption.
        before["quantity"] = 1
    movement = record(db, current_user, changed, "state_change", before)
    result = StateResult.model_validate(changed, from_attributes=True)
    if movement and data.consumption_state == "low" and before["state"] != "low":
        db.flush()
        low_stock(db, current_user, movement)
        offer = suggestion(db, current_user.house_id, changed.product_id, almost_empty=True)
        if offer and offer.status != "existing":
            result.movement_id = movement.id
            result.restock = offer
    db.commit()
    return result


class ConsumptionResult(FridgeItemBase):
    movement_id: int
    restock: Suggestion | None


@router.post("/consume/{fridge_item_id}", response_model=ConsumptionResult)
def consume_item(fridge_item_id: int, data: Consume, db: db_dependency,
                 current_user: Users = Depends(get_current_user)):
    return withdraw(fridge_item_id, data, db, current_user, "consume")


@router.post("/discard/{fridge_item_id}", response_model=ConsumptionResult)
def discard_item(fridge_item_id: int, data: Consume, db: db_dependency,
                 current_user: Users = Depends(get_current_user)):
    return withdraw(fridge_item_id, data, db, current_user, "discard")


@router.post("/restock")
def restock(data: Restock, db: db_dependency, current_user: Users = Depends(get_current_user)):
    return add_to_shopping(db, current_user, data)


def withdraw(fridge_item_id, data, db, current_user, action):
    lock_house(db, current_user.house_id)
    lot = active_lot(db, current_user.house_id, fridge_item_id, data.version)
    before = snapshot(db, lot)
    consume(lot, data.quantity)
    movement = record(db, current_user, lot, action, before)
    assert movement is not None
    db.flush()
    low_stock(db, current_user, movement)
    result = ConsumptionResult(
        **FridgeItemBase.model_validate(lot, from_attributes=True).model_dump(),
        movement_id=movement.id,
        restock=suggestion(db, current_user.house_id, lot.product_id),
    )
    db.commit()
    return result
