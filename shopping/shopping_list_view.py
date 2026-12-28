# type: ignore

from datetime import datetime
from fastapi import APIRouter, HTTPException, Depends, status, Request, Response, Header
from sqlalchemy import Date
from database import SessionLocal
from sqlalchemy.orm import Session
from shopping.catalogue import catalogue
from models import Product, Mall, Category, ShoppingList, ShoppingListItem, Users, House
from typing import List, Annotated
from pydantic import BaseModel, ConfigDict
from auth import get_current_user


def connection_required(current_user: Annotated[Users, Depends(get_current_user)]):
    if not current_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
    return current_user

def _normalize_etag(value: str) -> str:
    value = value.strip()
    if value.startswith("W/"):
        value = value[2:].lstrip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1]
    return value


def _if_none_match_matches(if_none_match: str, current_etag: str) -> bool:
    inm = if_none_match.strip()
    if inm == "*":
        return True

    current_norm = _normalize_etag(current_etag)
    candidates = [c.strip() for c in inm.split(",") if c.strip()]
    return any(_normalize_etag(c) == current_norm for c in candidates)

router = APIRouter(
    prefix="/shopping_list_view",
    tags=["shopping_list_view"],
    dependencies=[Depends(connection_required)]
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

class UserInList(BaseModel):
    id: int
    first_name: str
    last_name: str

    model_config = ConfigDict(from_attributes=True)

class ProductBase(BaseModel):
    id: int 
    name: str
    comment: str | None = None
    category: str | None = None
    fridge_product: bool

    model_config = ConfigDict(from_attributes=True)

class ShoppingListItemDetailed(BaseModel):
    id: int
    custom_sort_index: int | None = None
    added_by_user: UserInList | None = None
    quantity: int
    price: float | None = None
    in_promotion: bool
    need_coupons: bool
    status: str # pending / found / not_found / given_up

    product: ProductBase | None = None
    affected_user: UserInList | None = None

class ShoppingListView(BaseModel):
    id: int 
    # Maisons
    house_name: str | None = None

    # Centres commerciaux
    mall_name: str | None = None
    mall_location: str | None = None

    # Articles
    items: List[ShoppingListItemDetailed] | None = None


    created_at: datetime | None = None
    closed_at: datetime | None = None
    status: str # preparation / in_progress / completed
    total: float | None = None
    version: int

    model_config = ConfigDict(from_attributes=True)

class ShoppingListRecap(BaseModel):
    id: int

    house_name: str | None = None

    # Centres commerciaux
    mall_name: str | None = None
    mall_location: str | None = None

    number_of_items: int
    total: float | None = None

    created_at: datetime | None = None
    status: str # preparation / in_progress / completed

    model_config = ConfigDict(from_attributes=True)

@router.get("/shopping_list/current", response_model=ShoppingListView)
async def get_current_shopping_list_view(db: db_dependency, current_user: Users = Depends(get_current_user)):
    shopping_list = db.query(ShoppingList).filter(
        ShoppingList.house_id == current_user.house_id,
        ShoppingList.status.in_(["preparation", "in_progress"]),
    ).first()
    if shopping_list is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No current shopping list found for this house")
    
    mall = None
    if shopping_list.mall_id is not None:
        mall = catalogue(db, Mall, current_user.house_id).filter(Mall.id == shopping_list.mall_id).first()

    house = None
    if shopping_list.house_id is not None:
        house = db.query(House).filter(House.id == shopping_list.house_id).first()

    items = db.query(ShoppingListItem).filter(ShoppingListItem.shopping_list_id == shopping_list.id).all()

    items_detailed = []
    for item in items:
        product = None
        catalog_price = None
        if item.product_id is not None:
            product = catalogue(db, Product, current_user.house_id).filter(Product.id == item.product_id).first()
            catalog_price = product.default_price if product else None

        if item.comment is not None and product is not None:
            product.comment = item.comment #? On affiche le commentaire de la liste de course en priorité, s'il existe. C'est plus pertinent pour l'utilisateur que le commentaire générique du produit.
        
        user = None
        if item.affected_user_id is not None:
            user = db.query(Users).filter(Users.id == item.affected_user_id).first()

        added_by_user = None
        if item.added_by_user_id is not None:
            added_by_user = db.query(Users).filter(Users.id == item.added_by_user_id).first()

        category = None
        if product and product.category_id is not None:
            category = catalogue(db, Category, current_user.house_id).filter(Category.id == product.category_id).first()
            if category:
                product.category = category.name # type: ignore
        
        
        items_detailed.append(ShoppingListItemDetailed(
            id=item.id,
            custom_sort_index=item.custom_sort_index,
            quantity=item.quantity,
            price=catalog_price,
            status=item.status,
            in_promotion=item.in_promotion,
            need_coupons=item.need_coupons,
            product=ProductBase.from_orm(product) if product else None,
            affected_user=UserInList.from_orm(user) if user else None,
            added_by_user=UserInList.from_orm(added_by_user) if added_by_user else None

        ))

    return ShoppingListView(
        id=shopping_list.id,
        house_name=house.name if house else None,
        mall_name=mall.name if mall else None,
        mall_location=mall.location if mall else None,
        items=items_detailed,
        created_at=shopping_list.created_at,
        closed_at=shopping_list.closed_at,
        status=shopping_list.status,
        total=shopping_list.total,
        version=shopping_list.version
    )

@router.get("/shopping_list/last", response_model=ShoppingListView)
async def get_last_shopping_list_view(db: db_dependency, current_user: Users = Depends(get_current_user)):
    shopping_list = db.query(ShoppingList).filter(
        ShoppingList.house_id == current_user.house_id,
        ShoppingList.status == "completed"
    ).order_by(ShoppingList.created_at.desc()).first()
    if shopping_list is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No completed shopping list found for this house")
    
    # On réutilise la même logique que pour la liste courante
    mall = None
    if shopping_list.mall_id is not None:
        mall = catalogue(db, Mall, current_user.house_id).filter(Mall.id == shopping_list.mall_id).first()

    house = None
    if shopping_list.house_id is not None:
        house = db.query(House).filter(House.id == shopping_list.house_id).first()

    items = db.query(ShoppingListItem).filter(ShoppingListItem.shopping_list_id == shopping_list.id).all()
    items_detailed = []
    for item in items:
        product = None
        catalog_price = None
        if item.product_id is not None:
            product = catalogue(db, Product, current_user.house_id).filter(Product.id == item.product_id).first()
            catalog_price = product.default_price if product else None
        
        user = None
        if item.affected_user_id is not None:
            user = db.query(Users).filter(Users.id == item.affected_user_id).first()

        added_by_user = None
        if item.added_by_user_id is not None:
            added_by_user = db.query(Users).filter(Users.id == item.added_by_user_id).first()

        category = None
        if product and product.category_id is not None:
            category = catalogue(db, Category, current_user.house_id).filter(Category.id == product.category_id).first()
            if category:
                product.category = category.name # type: ignore
        
        items_detailed.append(ShoppingListItemDetailed(
            id=item.id,
            custom_sort_index=item.custom_sort_index,
            quantity=item.quantity,
            price=catalog_price,
            status=item.status,
            in_promotion=item.in_promotion,
            need_coupons=item.need_coupons,
            product=ProductBase.from_orm(product) if product else None,
            affected_user=UserInList.from_orm(user) if user else None,
            added_by_user=UserInList.from_orm(added_by_user) if added_by_user else None
        ))
    
    return ShoppingListView(
        id=shopping_list.id,
        house_name=house.name if house else None,
        mall_name=mall.name if mall else None,
        mall_location=mall.location if mall else None,
        items=items_detailed,
        created_at=shopping_list.created_at,
        closed_at=shopping_list.closed_at,
        status=shopping_list.status,
        total=shopping_list.total,
        version=shopping_list.version
    )

@router.get("/shopping_list/synchronize", response_model=ShoppingListView, responses={304: {"description": "Not Modified"}})
async def synchronize_current_shopping_list_view(db: db_dependency, response: Response, if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None, current_user: Users = Depends(get_current_user)):
    shopping_list = db.query(ShoppingList).filter(
        ShoppingList.house_id == current_user.house_id,
        ShoppingList.status.in_(["preparation", "in_progress"]),
    ).first()
    if shopping_list is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No current shopping list found for this house")
    
    # Deux listes successives peuvent avoir le même numéro de version.
    current_etag = f'"shopping-{shopping_list.id}-{shopping_list.version}-{shopping_list.status}"'
    response.headers["Cache-Control"] = "private, no-cache"

    # Standard HTTP: If-None-Match
    if if_none_match is not None and _if_none_match_matches(if_none_match, current_etag):
        raise HTTPException(status_code=status.HTTP_304_NOT_MODIFIED, detail="Shopping list has not been modified since the provided ETag", headers={"ETag": current_etag, "Cache-Control": "private, no-cache"})

    response.headers["ETag"] = current_etag
    return await get_current_shopping_list_view(db, current_user)

@router.get("/shopping_list/recap", response_model=ShoppingListRecap)
async def get_last_shopping_list_recap(db: db_dependency, current_user: Users = Depends(get_current_user)):
    shopping_list = db.query(ShoppingList).filter(
        ShoppingList.house_id == current_user.house_id,
        ShoppingList.status.in_(["preparation", "in_progress"])
    ).first()
    if shopping_list is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No current shopping list found for this house")

    mall = None
    if shopping_list.mall_id is not None:
        mall = catalogue(db, Mall, current_user.house_id).filter(Mall.id == shopping_list.mall_id).first()

    house = None
    if shopping_list.house_id is not None:
        house = db.query(House).filter(House.id == shopping_list.house_id).first()

    items_with_catalog_price = (
        db.query(ShoppingListItem.quantity, Product.default_price)
        .join(Product, ShoppingListItem.product_id == Product.id)
        .filter(ShoppingListItem.shopping_list_id == shopping_list.id)
        .all()
    )

    #! On rapelle que le total final est calculé à la cloture de la liste. D'ou ce calcul.
    current_total = sum((price or 0) * quantity for quantity, price in items_with_catalog_price)
    number_of_items = sum(quantity for quantity, _ in items_with_catalog_price)

    return ShoppingListRecap(
        id=shopping_list.id,
        house_name=house.name if house else None,
        mall_name=mall.name if mall else None,
        mall_location=mall.location if mall else None,
        number_of_items=number_of_items,
        total=current_total,
        created_at=shopping_list.created_at,
        status=shopping_list.status
    )

class ShoppingListItemForFridge(BaseModel):
    id: int
    product_id: int
    product_name: str
    quantity: int
class ShoppingListViewForFridge(BaseModel):
    id: int
    closed_at: datetime | None = None
    items: List[ShoppingListItemForFridge]

@router.get("/last_shopping_list/recap_for_fridge", response_model=ShoppingListViewForFridge)
async def get_last_shopping_list_recap_for_fridge(db: db_dependency, current_user: Users = Depends(get_current_user)):
    shopping_list = db.query(ShoppingList).filter(
        ShoppingList.house_id == current_user.house_id,
        ShoppingList.status == "completed"
    ).order_by(ShoppingList.closed_at.desc().nullslast(), ShoppingList.id.desc()).first()
    if shopping_list is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No completed shopping list found for this house")

    rows = (
        db.query(ShoppingListItem, Product)
        .join(Product, Product.id == ShoppingListItem.product_id)
        .filter(
            ShoppingListItem.shopping_list_id == shopping_list.id,
            ShoppingListItem.status == "found",
            Product.fridge_product.is_(True),
        )
        .order_by(ShoppingListItem.id)
        .all()
    )
    items_for_fridge = [
        ShoppingListItemForFridge(
            id=item.id, product_id=product.id, product_name=product.name, quantity=item.quantity
        )
        for item, product in rows
    ]

    return ShoppingListViewForFridge(
        id=shopping_list.id,
        closed_at=shopping_list.closed_at,
        items=items_for_fridge
    )
