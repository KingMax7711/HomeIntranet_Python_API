from typing import List

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError

from auth import db_dependency
from models import Mall
from shopping.catalogue import HouseId, catalogue

router = APIRouter(prefix="/malls", tags=["malls"])


class MallBase(BaseModel):
    id: int 
    name: str
    location: str | None = None

class MallCreate(BaseModel):
    name: str
    location: str | None = None

@router.get("/all", response_model=List[MallBase])
async def get_all_malls(db: db_dependency, house_id: HouseId):
    malls = catalogue(db, Mall, house_id).all()
    return malls

@router.get("/{mall_id}", response_model=MallBase)
async def get_mall(mall_id: int, db: db_dependency, house_id: HouseId):
    mall = catalogue(db, Mall, house_id).filter(Mall.id == mall_id).first()
    if mall is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mall not found")
    return mall

@router.post("/create", response_model=MallBase)
async def create_mall(mall: MallCreate, db: db_dependency, house_id: HouseId):
    db_mall = Mall(
        house_id=house_id,
        name=mall.name.lower(),
        location=mall.location.lower() if mall.location else None
    )
    db.add(db_mall)
    db.commit()
    db.refresh(db_mall)
    return db_mall

@router.put("/update/{mall_id}", response_model=MallBase)
async def update_mall(mall_id: int, mall: MallCreate, db: db_dependency, house_id: HouseId):
    db_mall = catalogue(db, Mall, house_id).filter(Mall.id == mall_id).first()
    if db_mall is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mall not found")
    db_mall.name = mall.name.lower() #type: ignore
    db_mall.location = mall.location.lower() if mall.location else None #type: ignore
    db.commit()
    db.refresh(db_mall)
    return db_mall

@router.delete("/delete/{mall_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mall(mall_id: int, db: db_dependency, house_id: HouseId):
    mall = catalogue(db, Mall, house_id).filter(Mall.id == mall_id).first()
    if mall is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mall not found")
    try:
        db.delete(mall)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Ce magasin est encore utilisé dans les courses.")