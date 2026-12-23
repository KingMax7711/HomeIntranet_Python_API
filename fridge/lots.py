from datetime import date, datetime, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from models import Fridge, FridgeItem, FridgeProductPreference

Mode = Literal["unit", "visual"]
State = Literal["full", "opened", "low"]


class LotFields(BaseModel):
    tracking_mode: Mode
    consumption_state: State | None
    version: int
    added_at: date | None = None

    @field_validator("added_at", mode="before")
    @classmethod
    def calendar_day(cls, value):
        return value.date() if isinstance(value, datetime) else value


class ChangeState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consumption_state: State
    version: int = Field(gt=0)


class Consume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(default=1, gt=0)
    version: int = Field(gt=0)


def initialize_lot(db: Session, house_id, lot: FridgeItem, mode: Mode | None):
    if mode is None:
        pref = db.query(FridgeProductPreference).filter_by(
            house_id=house_id, product_id=lot.product_id
        ).first()
        mode = pref.tracking_mode if pref is not None else "unit"
    lot.tracking_mode = mode
    lot.consumption_state = "full" if mode == "visual" else None


def active_lot(db: Session, house_id, item_id: int, version: int | None = None):
    lot = (
        db.query(FridgeItem)
        .join(Fridge, Fridge.id == FridgeItem.fridge_id)
        .filter(FridgeItem.id == item_id, Fridge.house_id == house_id,
                FridgeItem.archived_at.is_(None))
        .with_for_update(of=FridgeItem)
        .first()
    )
    if lot is None:
        raise HTTPException(404, "Fridge item not found")
    if version is not None and lot.version != version:
        raise HTTPException(409, "Stock modified. Refresh the fridge.")
    return lot


def change_state(db: Session, lot: FridgeItem, state: State):
    if lot.tracking_mode != "visual":
        raise HTTPException(409, "State requires visual tracking")
    if lot.consumption_state == state:
        return lot
    if lot.quantity > 1:
        lot.quantity -= 1
        lot = FridgeItem(
            product_id=lot.product_id, fridge_id=lot.fridge_id, quantity=1,
            added_at=lot.added_at, expiration_date=lot.expiration_date,
            source=lot.source, comment=lot.comment, tracking_mode="visual",
            import_id=lot.import_id,
        )
        db.add(lot)
    lot.consumption_state = state
    return lot


def consume(lot: FridgeItem, quantity: int):
    if quantity <= 0 or quantity > lot.quantity:
        raise HTTPException(409, "Invalid quantity for available stock")
    if lot.tracking_mode == "visual" and quantity != 1:
        raise HTTPException(409, "Finish one container at a time")
    lot.quantity -= quantity
    if lot.quantity == 0:
        lot.archived_at = datetime.now(timezone.utc)
