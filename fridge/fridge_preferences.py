from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert

from auth import get_current_user
from fridge.fridge_items import db_dependency
from models import Fridge, FridgeMovement, FridgeProductPreference, Product, Users


router = APIRouter(prefix="/fridge_preferences", tags=["fridge_preferences"])
CurrentUser = Annotated[Users, Depends(get_current_user)]


class Preference(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    default_fridge_id: int | None = Field(default=None, gt=0)
    tracking_mode: Literal["unit", "visual"] = "unit"
    units_per_package: int = Field(default=1, gt=0, le=2147483647)
    suggest_restock: bool = True
    minimum_quantity: int | None = Field(default=None, ge=0, le=2147483647)


def preference_key(db, user: Users, product_id: int):
    if user.house_id is None:
        raise HTTPException(403, "User is not in a house")
    if db.query(Product).filter_by(id=product_id, house_id=user.house_id).first() is None:
        raise HTTPException(404, "Product not found")
    return {"house_id": user.house_id, "product_id": product_id}


@router.get("/{product_id}", response_model=Preference)
def read_preferences(product_id: int, db: db_dependency, current_user: CurrentUser):
    key = preference_key(db, current_user, product_id)
    return db.query(FridgeProductPreference).filter_by(**key).one_or_none() or Preference()


class ManualDefaults(Preference):
    quantity: int = Field(gt=0)


@router.get("/{product_id}/manual", response_model=ManualDefaults)
def manual_defaults(product_id: int, db: db_dependency, current_user: CurrentUser):
    pref = Preference.model_validate(read_preferences(product_id, db, current_user))
    # Older additions have no flag. Recover their original quantity, never the remaining stock.
    row = (db.query(FridgeMovement.new_state)
           .filter(FridgeMovement.house_id == current_user.house_id,
                   FridgeMovement.product_id == product_id, FridgeMovement.action == "add",
                   FridgeMovement.new_state["remember_manual"].as_boolean().is_not(False))
           .order_by(FridgeMovement.id.desc()).first())
    added = row[0] if row and row[0] else {}
    if pref.default_fridge_id is None and added.get("fridge_id"):
        fridge = db.query(Fridge.id).filter_by(
            id=added["fridge_id"], house_id=current_user.house_id).first()
        if fridge:
            pref.default_fridge_id = fridge.id
        if added.get("mode") in ("unit", "visual"):
            pref.tracking_mode = added["mode"]
    return ManualDefaults(**pref.model_dump(), quantity=added.get("quantity") or pref.units_per_package)


@router.put("/{product_id}", response_model=Preference)
def save_preferences(product_id: int, data: Preference, db: db_dependency, current_user: CurrentUser):
    key = preference_key(db, current_user, product_id)
    if data.default_fridge_id is not None:
        fridge = db.query(Fridge).filter_by(
            id=data.default_fridge_id, house_id=current_user.house_id
        ).first()
        if fridge is None:
            raise HTTPException(404, "Fridge not found")

    values = data.model_dump()
    statement = insert(FridgeProductPreference).values(**key, **values)
    db.execute(statement.on_conflict_do_update(
        constraint="uq_fridge_preference_house_product",
        set_={**values, "updated_at": func.now()},
    ))
    db.commit()
    return data


@router.delete("/{product_id}", status_code=204)
def reset_preferences(product_id: int, db: db_dependency, current_user: CurrentUser):
    key = preference_key(db, current_user, product_id)
    db.query(FridgeProductPreference).filter_by(**key).delete()
    db.commit()
    return Response(status_code=204)


class RestockPreference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suggest_restock: bool
    minimum_quantity: int = Field(ge=0, le=2147483647)


@router.patch("/{product_id}/restock", response_model=RestockPreference)
def configure_restock(product_id: int, data: RestockPreference, db: db_dependency,
                      current_user: CurrentUser):
    key = preference_key(db, current_user, product_id)
    values = data.model_dump()
    stmt = insert(FridgeProductPreference).values(**key, **values)
    db.execute(stmt.on_conflict_do_update(
        constraint="uq_fridge_preference_house_product",
        set_={**values, "updated_at": func.now()},
    ))
    db.commit()
    return data
