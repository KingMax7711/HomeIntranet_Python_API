from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import db_dependency
from models import House, Product, ProductRecurrence
from shopping.catalogue import HouseId, catalogue
from shopping.preparation import lock_house, recurring_products

router = APIRouter(prefix="/product_recurrences", tags=["products_recurrences"])


class ProductRecurrenceBase(BaseModel):
    id: int
    product_id: int
    house_id: int

class ProductRecurrenceDetailled(ProductRecurrenceBase):
    id: int
    product_id: int
    product_name: str | None = None
    house_id: int
    house_name: str | None = None

class ProductRecurrenceCreate(BaseModel):
    product_id: int


def unique_recurrences(db, house_id):
    return (recurring_products(db, house_id).distinct(ProductRecurrence.product_id)
            .order_by(ProductRecurrence.product_id, ProductRecurrence.id))


@router.get("/all", response_model=list[ProductRecurrenceBase])
def get_all_product_recurrences(db: db_dependency, house_id: HouseId):
    return unique_recurrences(db, house_id).all()


@router.get("/all_detailled", response_model=list[ProductRecurrenceDetailled])
def get_all_product_recurrences_detailled(db: db_dependency, house_id: HouseId):
    return (unique_recurrences(db, house_id).join(House, House.id == ProductRecurrence.house_id)
            .with_entities(ProductRecurrence.id, ProductRecurrence.product_id, ProductRecurrence.house_id,
                           Product.name.label("product_name"), House.name.label("house_name")).all())


@router.post("/create", response_model=ProductRecurrenceBase)
def create_product_recurrence(product_recurrence: ProductRecurrenceCreate, db: db_dependency, house_id: HouseId):
    lock_house(db, house_id)
    product_id = product_recurrence.product_id
    if not catalogue(db, Product, house_id).filter(Product.id == product_id).with_for_update().first():
        raise HTTPException(404, "Article introuvable")
    existing = (db.query(ProductRecurrence).filter_by(house_id=house_id, product_id=product_id)
                .order_by(ProductRecurrence.id).first())
    if existing:
        return existing
    recurrence = ProductRecurrence(product_id=product_id, house_id=house_id)
    db.add(recurrence)
    db.commit()
    db.refresh(recurrence)
    return recurrence


@router.delete("/delete/{product_recurrence_id}", response_model=ProductRecurrenceBase)
def delete_product_recurrence(product_recurrence_id: int, db: db_dependency, house_id: HouseId):
    lock_house(db, house_id)
    row = recurring_products(db, house_id).filter(ProductRecurrence.id == product_recurrence_id).first()
    if row is None:
        raise HTTPException(404, "Récurrence introuvable")
    result = ProductRecurrenceBase(id=row.id, product_id=row.product_id, house_id=house_id)
    # Les doublons historiques représentent la même règle affichée une seule fois.
    db.query(ProductRecurrence).filter_by(house_id=house_id, product_id=row.product_id).delete()
    db.commit()
    return result
