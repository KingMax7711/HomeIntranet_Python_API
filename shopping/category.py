from typing import List

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from auth import db_dependency
from models import Category, Product, ShoppingListItem
from shopping.catalogue import HouseId, catalogue
from shopping.list_versioning import increment_current_list_version

router = APIRouter(prefix="/categories", tags=["categories"])


class CategoryBase(BaseModel):
    id: int 
    name: str

class CategoryCreate(BaseModel):
    name: str

@router.get("/all", response_model=List[CategoryBase])
async def get_all_categories(db: db_dependency, house_id: HouseId):
    categories = catalogue(db, Category, house_id).all()
    return categories

@router.get("/search/{name}", response_model=List[CategoryBase])
async def search_categories(name: str, db: db_dependency, house_id: HouseId):
    categories = catalogue(db, Category, house_id).filter(Category.name.contains(name.lower())).all()
    return categories

@router.get('/total', response_model=int)
async def get_total_categories(db: db_dependency, house_id: HouseId):
    return catalogue(db, Category, house_id).count()


@router.post("/create", response_model=CategoryBase)
async def create_category(category: CategoryCreate, db: db_dependency, house_id: HouseId):
    db_category = Category(house_id=house_id, name=category.name.lower())
    db.add(db_category)
    try:
        db.commit()
        db.refresh(db_category)
        return db_category
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Category already exists")
    
@router.put("/update/{category_id}", response_model=CategoryBase)
async def update_category(category_id: int, category: CategoryCreate, db: db_dependency, house_id: HouseId):
    db_category = catalogue(db, Category, house_id).filter(Category.id == category_id).first()
    if not db_category:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")
    if len(category.name.strip()) == 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Category name cannot be empty")
    
    db_category.name = category.name.lower() #type: ignore
    try:
        affected_rows = db.query(ShoppingListItem.shopping_list_id).join(Product, ShoppingListItem.product_id == Product.id).filter(Product.category_id == category_id).distinct().all()
        for shopping_list_id, in affected_rows:
            increment_current_list_version(db, shopping_list_id=shopping_list_id)
        db.commit()
        db.refresh(db_category)
        return db_category
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Category with this name already exists")

@router.delete("/delete/{category_id}")
async def delete_category(category_id: int, db: db_dependency, house_id: HouseId):
    force_delete = False
    category = catalogue(db, Category, house_id).filter(Category.id == category_id).first()
    if not category:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")
    affected_rows = db.query(ShoppingListItem.shopping_list_id).join(Product, ShoppingListItem.product_id == Product.id).filter(Product.category_id == category_id).distinct().all()
    
    db_products_linked = catalogue(db, Product, house_id).filter(Product.category_id == category_id).all()
    for product in db_products_linked:
        force_delete = True
        product.category_id = None #type: ignore

    try:
        db.flush()
        db.delete(category)
        for shopping_list_id, in affected_rows:
            increment_current_list_version(db, shopping_list_id=shopping_list_id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Cette suppression créerait des articles en double.")
    return {"detail": "Category deleted successfully, take care, some products were linked to this category and have now no category" if force_delete else "Category deleted successfully"}

