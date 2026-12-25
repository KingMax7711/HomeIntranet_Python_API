from fridge.movements import record as record_movement
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from auth import get_current_user
from fridge.fridge_items import db_dependency
from fridge.lots import Mode
from models import (Fridge, FridgeImport, FridgeItem, FridgeProductPreference as Pref,
                    House, Product, ShoppingList, ShoppingListItem as Article, Users)

router = APIRouter(prefix="/fridge_imports", tags=["fridge_imports"])
CurrentUser = Annotated[Users, Depends(get_current_user)]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shopping_list_item_id: int = Field(gt=0)
    action: Literal["import", "ignore"]
    fridge_id: int | None = Field(default=None, gt=0)
    units_per_package: int = Field(default=1, gt=0, le=2147483647)
    tracking_mode: Mode = "unit"
    expiration_date: date | None = None
    comment: str | None = None
    remember: bool = False


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shopping_list_id: int = Field(gt=0)
    items: list[Decision] = Field(min_length=1)


def eligible(db, house_id):
    return (
        db.query(Article, Product, FridgeImport)
        .join(ShoppingList, ShoppingList.id == Article.shopping_list_id)
        .join(Product, Product.id == Article.product_id)
        .outerjoin(FridgeImport, FridgeImport.shopping_list_item_id == Article.id)
        .filter(Product.house_id == house_id, ShoppingList.house_id == house_id, ShoppingList.status == "completed",
                Article.status == "found", Article.quantity > 0, Product.fridge_product.is_(True),
                or_(FridgeImport.id.is_(None), FridgeImport.status == "ignored"))
    )


@router.get("/pending")
def pending(db: db_dependency, current_user: CurrentUser):
    house = db.get(House, current_user.house_id) if current_user.house_id else None
    if not house:
        return []
    started = house.fridge_tracking_started_at
    previous = db.query(ShoppingList.id).filter(
        ShoppingList.house_id == house.id, ShoppingList.status == "completed",
        ShoppingList.closed_at < started
    ).order_by(ShoppingList.closed_at.desc(), ShoppingList.id.desc()).limit(1).scalar()
    rows = (eligible(db, house.id)
            .with_entities(ShoppingList.id, ShoppingList.closed_at,
                           func.count(Article.id), func.count(FridgeImport.id))
            .group_by(ShoppingList.id, ShoppingList.closed_at)
            .order_by(ShoppingList.closed_at.desc().nullslast(), ShoppingList.id.desc()).all())
    return [
        dict(id=key, closed_at=closed, remaining=count-ignored, ignored=ignored,
             legacy=closed is None or closed < started,
             suggest=count > ignored and (key == previous or (closed is not None and closed >= started)))
        for key, closed, count, ignored in rows
    ]


def completed_list(db, house_id, list_id, lock=False):
    query = db.query(ShoppingList).filter_by(id=list_id, house_id=house_id, status="completed")
    row = (query.with_for_update() if lock else query).first()
    if not row:
        raise HTTPException(404, "Liste terminée introuvable.")
    return row


@router.get("/preview/{list_id}")
def preview(list_id: int, db: db_dependency, current_user: CurrentUser):
    house = current_user.house_id
    completed_list(db, house, list_id)
    stock = dict(db.query(FridgeItem.product_id, func.sum(FridgeItem.quantity))
                 .join(Fridge, Fridge.id == FridgeItem.fridge_id)
                 .filter(Fridge.house_id == house, FridgeItem.archived_at.is_(None))
                 .group_by(FridgeItem.product_id).all())
    rows = (eligible(db, house).filter(Article.shopping_list_id == list_id)
            .outerjoin(Pref, (Pref.product_id == Product.id) & (Pref.house_id == house))
            .add_entity(Pref).order_by(Article.id).all())
    return [
        dict(shopping_list_item_id=item.id, name=product.name, quantity=item.quantity,
             ignored=decision is not None, existing=stock.get(product.id, 0),
             fridge_id=pref.default_fridge_id if pref else None,
             tracking_mode=pref.tracking_mode if pref else "unit",
             units_per_package=pref.units_per_package if pref else 1)
        for item, product, decision, pref in rows
    ]


def apply_batch(data, db, user):
    house = user.house_id
    completed_list(db, house, data.shopping_list_id, lock=True)
    choices = {entry.shopping_list_item_id: entry for entry in data.items}
    if len(choices) != len(data.items):
        raise HTTPException(422, "Un article apparaît plusieurs fois.")
    rows = (eligible(db, house)
            .filter(Article.shopping_list_id == data.shopping_list_id, Article.id.in_(choices))
            .order_by(Article.id).with_for_update(of=Article).all())
    if len(rows) != len(choices):
        raise HTTPException(409, "La liste a changé ou a déjà été rangée. Recharge la liste.")
    destinations = {entry.fridge_id for entry in data.items if entry.action == "import"}
    allowed = db.query(Fridge.id).filter(Fridge.house_id == house, Fridge.id.in_(destinations)).all()
    if destinations != {row.id for row in allowed}:
        raise HTTPException(404, "Choisis un frigo de la maison.")
    for item, product, record in rows:
        entry = choices[item.id]
        ignore = entry.action == "ignore"
        if record is not None and ignore:
            continue
        if record is None:
            record = FridgeImport(shopping_list_item_id=item.id)
            db.add(record)
        record.processed_at = func.now()
        record.processed_by_user_id = user.id
        record.purchased_quantity = item.quantity
        record.units_per_package = 1 if ignore else entry.units_per_package
        record.status = "ignored" if ignore else "imported"
        record.imported_quantity = 0 if ignore else item.quantity * entry.units_per_package
        if record.imported_quantity > 2147483647:
            raise HTTPException(422, "Quantité trop grande.")
        if ignore:
            continue
        db.flush()
        lot = FridgeItem(
            import_id=record.id, product_id=product.id, fridge_id=entry.fridge_id,
            quantity=record.imported_quantity, tracking_mode=entry.tracking_mode,
            consumption_state="full" if entry.tracking_mode == "visual" else None,
            added_at=date.today(), expiration_date=entry.expiration_date,
            source="shopping_list", comment=entry.comment,
        )
        db.add(lot)
        record_movement(db, user, lot, "import")
        if entry.remember:
            values = dict(default_fridge_id=entry.fridge_id, tracking_mode=entry.tracking_mode,
                          units_per_package=entry.units_per_package)
            stmt = insert(Pref).values(house_id=house, product_id=product.id, **values)
            db.execute(stmt.on_conflict_do_update(
                constraint="uq_fridge_preference_house_product",
                set_={**values, "updated_at": func.now()},
            ))
    return sorted(destinations)


@router.post("/confirm")
def confirm(data: Batch, db: db_dependency, current_user: CurrentUser):
    try:
        destinations = apply_batch(data, db, current_user)
        db.commit()
        return {"fridge_ids": destinations}
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Stock modifié. Recharge la liste.") from exc
    except Exception:
        db.rollback()
        raise
