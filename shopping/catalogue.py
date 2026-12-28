"""Portée du catalogue déterminée exclusivement par la session authentifiée."""
from typing import Annotated

from fastapi import Depends, HTTPException
from sqlalchemy import select

from auth import get_current_user
from models import Mall, Users


def require_house(user: Annotated[Users, Depends(get_current_user)]) -> int:
    if user.house_id is None:
        raise HTTPException(403, "Rejoins une maison pour utiliser le catalogue.")
    return user.house_id


HouseId = Annotated[int, Depends(require_house)]


def catalogue(db, model, house_id):
    if house_id is None:
        raise HTTPException(403, "Maison requise")
    return db.query(model).filter(model.house_id == house_id)


def check_mall(db, house_id, mall_id):
    if mall_id is not None and not db.scalar(select(Mall.id).where(
            Mall.house_id == house_id, Mall.id == mall_id)):
        raise HTTPException(404, "Magasin introuvable")
