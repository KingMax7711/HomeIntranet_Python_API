from hashlib import sha256
from fastapi import Response
from fastapi.responses import JSONResponse
from fridge.fridge_imports import pending
from fridge.lots import LotFields
from datetime import date, timedelta
from click import command
from fastapi import APIRouter, HTTPException, Depends, status, Request
from sqlalchemy import Date, func
from database import SessionLocal
from sqlalchemy.orm import Session
from shopping.catalogue import catalogue
from models import House, Users, Fridge, FridgeItem, Product, Category, FridgeMovement
from typing import List, Annotated
from pydantic import BaseModel, ConfigDict
from auth import get_current_user

def connection_required(current_user: Annotated[Users, Depends(get_current_user)]):
    if not current_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
    return current_user

router = APIRouter(
    prefix="/fridge_items_view",
    tags=["fridge_items_view"], 
    dependencies=[Depends(connection_required)]
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

class ProductDetailed(BaseModel):
    id: int
    name: str
    comment: str | None = None
    category_id: int | None = None
    category_name: str | None = None

class FridgeItemDetailed(LotFields):
    consume_first: bool = False
    id: int 
    product: ProductDetailed
    fridge_id: int
    quantity: int
    expiration_date: date | None = None
    source: str | None = None
    comment: str | None = None

def first_lots(items, today: date) -> set[int]:
    """First eligible lot per product/mode in one fridge. Exclude overdue lots."""
    def priority(item):
        return (
            item.expiration_date is None, item.expiration_date or date.max,
            item.consumption_state == "full",
            item.added_at is None, item.added_at, item.id,
        )

    selected = {}
    for item in sorted(items, key=priority):
        if item.expiration_date is None or item.expiration_date >= today:
            selected.setdefault((item.product_id, item.tracking_mode), item.id)
    return set(selected.values())


class FridgeItemLite(BaseModel):
    id: int
    product_name: str
    quantity: int
    expiration_date: date | None = None

class FridgeRecap(BaseModel):
    fridge_id: int
    fridge_name: str
    fridge_main: bool
    number_of_items: int

class FridgeDetailed(BaseModel):
    id: int
    house_id: int
    house_name: str
    name: str
    main: bool
    items: List[FridgeItemDetailed]

@router.get("/my_fridges_recap", response_model=List[FridgeRecap])
async def get_my_fridges_recap(
    current_user: Users = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    fridges = db.query(Fridge).filter(Fridge.house_id == current_user.house_id).all()
    fridge_recaps = []
    for fridge in fridges:
        number_of_items = db.query(FridgeItem).filter(FridgeItem.fridge_id == fridge.id, FridgeItem.archived_at.is_(None)).count()
        fridge_recap = FridgeRecap(
            fridge_id=fridge.id, #type: ignore
            fridge_name=fridge.name, #type: ignore
            fridge_main=fridge.main, #type: ignore
            number_of_items=number_of_items
        )
        fridge_recaps.append(fridge_recap)
    return fridge_recaps

@router.get("/fridge_detailed/{fridge_id}", response_model=FridgeDetailed)
async def get_fridge_detailed(
    fridge_id: int,
    current_user: Users = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    fridge = db.query(Fridge).filter(Fridge.id == fridge_id).first()
    if not fridge:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fridge not found")
    if fridge.house_id != current_user.house_id: #type: ignore
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")

    items = db.query(FridgeItem).filter(FridgeItem.fridge_id == fridge.id, FridgeItem.archived_at.is_(None)).all()
    house = db.query(House).filter(House.id == fridge.house_id).first() if fridge.house_id else None #type: ignore
    fridge_items = []
    first_ids = first_lots(items, date.today())
    for item in items:
        product = catalogue(db, Product, current_user.house_id).filter(Product.id == item.product_id).first()
        category = catalogue(db, Category, current_user.house_id).filter(Category.id == product.category_id).first() if product and product.category_id else None #type: ignore
        fridge_item = FridgeItemDetailed(
            id=item.id, #type: ignore
            product=ProductDetailed(
                id=product.id, #type: ignore
                name=product.name, #type: ignore
                comment=product.comment, #type: ignore
                category_id=product.category_id, #type: ignore
                category_name=category.name if category else None #type: ignore
            ),
            fridge_id=item.fridge_id, #type: ignore
            consume_first=item.id in first_ids,
            tracking_mode=item.tracking_mode,
            consumption_state=item.consumption_state,
            version=item.version,
            quantity=item.quantity, #type: ignore
            added_at=item.added_at, #type: ignore
            expiration_date=item.expiration_date, #type: ignore
            source=item.source, #type: ignore
            comment=item.comment #type: ignore
        )
        fridge_items.append(fridge_item)

    return FridgeDetailed(
        id=fridge.id, #type: ignore
        house_id=fridge.house_id, #type: ignore
        house_name=house.name if house else None, #type: ignore
        name=fridge.name, #type: ignore
        main=fridge.main, #type: ignore
        items=fridge_items
    )


def stock_origins(db: Session, house_id, lot_ids):
    """First snapshot per active lot, including the pre-change stock for legacy lots."""
    if not lot_ids:
        return {}
    m = FridgeMovement
    rows = (db.query(m.fridge_item_id, m.action, m.previous_state["quantity"].as_integer(),
                     m.new_state["quantity"].as_integer())
            .filter(m.house_id == house_id, m.fridge_item_id.in_(lot_ids))
            .distinct(m.fridge_item_id).order_by(m.fridge_item_id, m.id).all())
    return {key: (before or after, action in ("add", "import"))
            for key, action, before, after in rows}


def inventory(db: Session, current_user: Users):
    house_id = current_user.house_id
    if house_id is None:
        return {"house_id": None, "fridges": [], "pending": []}
    # One ordered join also returns empty fridges. Keep the payload stable for ETags.
    rows = (db.query(Fridge, FridgeItem, Product.name)
            .outerjoin(FridgeItem, (FridgeItem.fridge_id == Fridge.id)
                       & FridgeItem.archived_at.is_(None))
            .outerjoin(Product, (Product.id == FridgeItem.product_id) & (Product.house_id == house_id))
            .filter(Fridge.house_id == house_id)
            .order_by(Fridge.main.desc(), Fridge.id, FridgeItem.id).all())
    groups = {}
    for fridge, lot, name in rows:
        if fridge.id not in groups:
            groups[fridge.id] = (fridge, [])
        if lot is not None:
            groups[fridge.id][1].append((lot, name))
    origins = stock_origins(db, house_id, [lot.id for _, lot, _ in rows
                                           if lot is not None and lot.tracking_mode == "unit"])
    today = date.today()
    result = []
    for fridge, entries in groups.values():
        priority = first_lots([lot for lot, _ in entries], today)
        items = [
            dict(id=lot.id, product_id=lot.product_id, product_name=name or "Produit",
                 fridge_id=fridge.id, quantity=lot.quantity, version=lot.version,
                 added_at=lot.added_at.date() if lot.added_at else None,
                 expiration_date=lot.expiration_date, comment=lot.comment,
                 tracking_mode=lot.tracking_mode, consumption_state=lot.consumption_state,
                 initial_quantity=origins.get(lot.id, (lot.quantity, False))[0],
                 origin_recorded=origins.get(lot.id, (lot.quantity, False))[1],
                 consume_first=lot.id in priority)
            for lot, name in entries
        ]
        result.append(dict(fridge_id=fridge.id, fridge_name=fridge.name or "Frigo",
                           fridge_main=fridge.main, number_of_items=len(items), items=items))
    return {"house_id": house_id, "fridges": result, "pending": pending(db, current_user)}


class HomeSummary(BaseModel):
    house_id: int | None
    fridges: int = 0
    products: int = 0
    soon: int = 0
    expired: int = 0
    pending_lists: int = 0
    expired_names: tuple[str, ...] = ()
    soon_names: tuple[str, ...] = ()


@router.get("/home_summary", response_model=HomeSummary)
def home_summary(response: Response, current_user: Users = Depends(get_current_user),
                 db: Session = Depends(get_db), today: date | None = None):
    response.headers["Cache-Control"] = "private, no-store"
    house_id = current_user.house_id
    if house_id is None:
        return HomeSummary(house_id=None)
    # Match the inventory cards, including their earliest dated lot and local calendar day.
    day = today or date.today()
    cutoff = day + timedelta(days=min(3, (date.max - day).days))
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    groups = (db.query(Fridge.id.label("fridge"), FridgeItem.product_id.label("product"),
                       func.min(FridgeItem.expiration_date).label("expiry"))
              .outerjoin(FridgeItem, (FridgeItem.fridge_id == Fridge.id)
                         & FridgeItem.archived_at.is_(None))
              .filter(Fridge.house_id == house_id)
              .group_by(Fridge.id, FridgeItem.product_id, FridgeItem.tracking_mode).subquery())
    counts = db.query(
        func.count(groups.c.fridge.distinct()), func.count(groups.c.product),
        func.count().filter(groups.c.expiry.between(day, cutoff)),
        func.count().filter(groups.c.expiry < day),
    ).one()
    def preview(condition):
        # Four distinct names let the card show three and indicate overflow.
        rows = (db.query(Product.name).select_from(groups)
                .join(Product, Product.id == groups.c.product)
                .filter(Product.house_id == house_id, condition, Product.name.isnot(None))
                .group_by(Product.name)
                .order_by(func.min(groups.c.expiry), Product.name).limit(4).all())
        return tuple(name for name, in rows)

    return HomeSummary(house_id=house_id, fridges=counts[0], products=counts[1],
                       soon_names=preview(groups.c.expiry.between(day, cutoff)) if counts[2] else (),
                       expired_names=preview(groups.c.expiry < day) if counts[3] else (),
                       soon=counts[2], expired=counts[3],
                       pending_lists=sum(row["suggest"] for row in pending(db, current_user)))


def inventory_response(payload, if_none_match):
    from fastapi.encoders import jsonable_encoder

    response = JSONResponse(jsonable_encoder(payload))
    tag = '"' + sha256(response.body).hexdigest() + '"'
    headers = {"ETag": tag, "Cache-Control": "private, no-store", "Vary": "Authorization"}
    if any(value.strip().removeprefix("W/") in (tag, "*")
           for value in (if_none_match or "").split(",")):
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    return response


@router.get("/synchronize")
def synchronize(request: Request, current_user: Users = Depends(get_current_user),
                db: Session = Depends(get_db)):
    # Read stock and outstanding purchases from the same PostgreSQL snapshot.
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    payload = inventory(db, current_user)
    return inventory_response(payload, request.headers.get("if-none-match"))
