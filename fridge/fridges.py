from shopping.preparation import lock_house
from fastapi import APIRouter, HTTPException, Depends, status, Request
from database import SessionLocal
from sqlalchemy.orm import Session
from models import Users, Fridge, FridgeItem
from typing import Annotated
from pydantic import BaseModel, StringConstraints
from auth import get_current_user

def connection_required(current_user: Annotated[Users, Depends(get_current_user)]):
    if not current_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
    return current_user

router = APIRouter(
    prefix="/fridges",
    tags=["fridges"], 
    dependencies=[Depends(connection_required)]
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

class FridgeBase(BaseModel):
    id: int 
    house_id: int
    name: str
    main: bool

class FridgeCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    main: bool = False


def clear_main(db, house_id):
    db.query(Fridge).filter(Fridge.house_id == house_id, Fridge.main.is_(True)).update(
        {Fridge.main: False}, synchronize_session="fetch"
    )


@router.post("/create", response_model=FridgeBase)
async def create_fridge(fridge: FridgeCreate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    if not current_user.house_id: #type: ignore
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User is not in a house")
    lock_house(db, current_user.house_id)
    if fridge.main:
        clear_main(db, current_user.house_id)

    new_fridge = Fridge(
        house_id=current_user.house_id,
        name=fridge.name,
        main=fridge.main
    )
    db.add(new_fridge)
    db.commit()
    db.refresh(new_fridge)
    return new_fridge

@router.post("/update/{fridge_id}", response_model=FridgeBase)
async def update_fridge(fridge_id: int, fridge_update: FridgeCreate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    lock_house(db, current_user.house_id)
    fridge = (db.query(Fridge).filter(Fridge.id == fridge_id, Fridge.house_id == current_user.house_id)
              .with_for_update().first())
    if not fridge:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fridge not found")

    if fridge_update.main:
        clear_main(db, current_user.house_id)

    fridge.name = fridge_update.name # type: ignore
    fridge.main = fridge_update.main # type: ignore
    db.commit()
    db.refresh(fridge)
    return fridge

@router.delete("/delete/{fridge_id}")
async def delete_fridge(fridge_id: int, db: db_dependency, current_user: Users = Depends(get_current_user)):
    lock_house(db, current_user.house_id)
    fridge = (db.query(Fridge).filter(Fridge.id == fridge_id, Fridge.house_id == current_user.house_id)
              .with_for_update().first())
    if not fridge:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Fridge not found")
    
    # Recheck under lock: another member may have stocked the fridge since the dialog opened.
    items = db.query(FridgeItem).filter(FridgeItem.fridge_id == fridge_id).with_for_update().all()
    if any(item.archived_at is None for item in items):
        raise HTTPException(409, "Déplace ou retire les produits avant de supprimer ce frigo.")
    for item in items:
        db.delete(item)
    db.flush()

    db.delete(fridge)
    db.commit()
    return {"detail": "Fridge deleted successfully"}