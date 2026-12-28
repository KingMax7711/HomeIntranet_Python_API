from typing import List

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from auth import db_dependency
from models import Category, Product, ShoppingListItem
from shopping.catalogue import HouseId, catalogue
from shopping.list_versioning import increment_current_list_version

router = APIRouter(prefix="/products", tags=["products"])


class ProductBase(BaseModel):
    id: int 
    name: str
    default_price: float | None = None
    comment: str | None = None
    category_id: int | None = None
    fridge_product: bool

class ProductCreate(BaseModel):
    name: str
    default_price: float | None = None
    comment: str | None = None
    category_id: int | None = None
    fridge_product: bool = False

@router.get("/all", response_model=List[ProductBase])
async def get_all_products(db: db_dependency, house_id: HouseId):
    products = catalogue(db, Product, house_id).all()
    return products

@router.get("/get/{product_id}", response_model=ProductBase)
async def get_product(product_id: int, db: db_dependency, house_id: HouseId):
    product = catalogue(db, Product, house_id).filter(Product.id == product_id).first()
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product

@router.get("/total", response_model=int)
async def get_total_products(db: db_dependency, house_id: HouseId):
    total = catalogue(db, Product, house_id).count()
    return total

@router.get("/search/{name}", response_model=List[ProductBase])
async def search_products(name: str, db: db_dependency, house_id: HouseId):
    products = catalogue(db, Product, house_id).filter(Product.name.contains(name.lower())).all()
    return products

@router.delete("/delete/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(product_id: int, db: db_dependency, house_id: HouseId):
    product = catalogue(db, Product, house_id).filter(Product.id == product_id).first()
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    # Ne jamais effacer les lignes de courses ni les lots en cascade.
    try:
        db.delete(product)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Ce produit est encore utilisé dans la maison.")


@router.put("/update/{product_id}", response_model=ProductBase)
async def update_product(product_id: int, product: ProductCreate, db: db_dependency, house_id: HouseId):
    db_product = catalogue(db, Product, house_id).filter(Product.id == product_id).first()
    if db_product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")

    if product.category_id is not None:
        category = catalogue(db, Category, house_id).filter(Category.id == product.category_id).first()
        if category is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    db_product.name = product.name.lower() # type: ignore
    db_product.default_price = product.default_price # type: ignore
    db_product.comment = product.comment # type: ignore
    db_product.category_id = product.category_id # type: ignore
    db_product.fridge_product = product.fridge_product # type: ignore
    try:
        affected_rows = db.query(ShoppingListItem.shopping_list_id).filter(ShoppingListItem.product_id == product_id).distinct().all()
        for shopping_list_id, in affected_rows:
            increment_current_list_version(db, shopping_list_id=shopping_list_id)
        db.commit()
        db.refresh(db_product)
        return db_product
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Product already exists")

@router.post("/create", response_model=ProductBase)
async def create_product(product: ProductCreate, db: db_dependency, house_id: HouseId):
    if product.category_id is not None:
        category = catalogue(db, Category, house_id).filter(Category.id == product.category_id).first()
        if category is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    db_product = Product(
        house_id=house_id,
        name=product.name.lower(),
        default_price=product.default_price,
        comment=product.comment,
        category_id=product.category_id,
        fridge_product=product.fridge_product
    )
    db.add(db_product)
    try:
        db.commit()
        db.refresh(db_product)
        return db_product
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Product already exists")
    
