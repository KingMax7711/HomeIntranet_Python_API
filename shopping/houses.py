from notification_events import membership
import hmac
import secrets
import string
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, HTTPException, Depends, status, Response
from database import SessionLocal
from sqlalchemy.orm import Session
from models import House, Users
from typing import List, Annotated
from pydantic import BaseModel, ConfigDict
from auth import SECRET_KEY, get_current_user

def connection_required(response: Response, current_user: Annotated[Users, Depends(get_current_user)]):
    if not current_user:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not enough permissions")
    response.headers["Cache-Control"] = "private, no-store"
    return current_user

router = APIRouter(
    prefix="/houses",
    tags=["houses"], 
    dependencies=[Depends(connection_required)]
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

db_dependency = Annotated[Session, Depends(get_db)]

class HouseBase(BaseModel):
    id: int 
    name: str

class UserPublic(BaseModel):
    id: int
    first_name: str
    last_name: str
    privileges: str | None = None
    model_config = ConfigDict(from_attributes=True)

class HouseDetailed(HouseBase):
    members: list[UserPublic]


class HouseCreate(BaseModel):
    name: str


class InvitationRequest(BaseModel):
    invitation_code: str


class InvitationResponse(InvitationRequest):
    expires_at: datetime


def _member(db: Session, user_id: int) -> Users:
    # Toutes les écritures verrouillent d'abord le compte, puis la maison.
    member = db.query(Users).filter(Users.id == user_id).populate_existing().with_for_update().first()
    if member is None:
        raise HTTPException(404, "User not found")
    return member


def _house(db: Session, member: Users) -> House:
    house = db.query(House).filter(House.id == member.house_id).with_for_update().first()
    if house is None:
        raise HTTPException(404, "You don't seem to belong to a house")
    return house


def _digest(code: str) -> str:
    return hmac.digest(SECRET_KEY.encode(), b"house-invitation:" + code.encode("ascii"), "sha256").hex()


@router.get("/all", response_model=List[HouseBase])
def get_all_houses(db: db_dependency, current_user: Users = Depends(get_current_user)):
    # L'annuaire complet est réservé à /admin/houses.
    return db.query(House).join(Users, Users.house_id == House.id).filter(Users.id == current_user.id).all()


@router.get("/my_house", response_model=HouseDetailed)
def get_house(db: db_dependency, current_user: Users = Depends(get_current_user)):
    current_house = db.query(Users.house_id).filter(Users.id == current_user.id).scalar_subquery()
    rows = (db.query(House.id, House.name, Users)
            .join(Users, Users.house_id == House.id)
            .filter(House.id == current_house).all())
    if not rows:
        raise HTTPException(404, "You don't seem to belong to a house")
    return HouseDetailed(id=rows[0][0], name=rows[0][1], members=[row[2] for row in rows])


@router.post("/create", response_model=HouseBase)
def create_house(house: HouseCreate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    member = _member(db, current_user.id)
    if member.house_id is not None:
        raise HTTPException(400, "User already belongs to a house")
    new_house = House(name=house.name.lower())
    db.add(new_house)
    db.flush()
    member.house_id = new_house.id
    db.commit()
    return new_house


@router.put("/update", response_model=HouseBase)
def update_house(house: HouseCreate, db: db_dependency, current_user: Users = Depends(get_current_user)):
    db_house = _house(db, _member(db, current_user.id))
    db_house.name = house.name.lower()
    db.commit()
    return db_house


@router.post("/generate_invitation_code", response_model=InvitationResponse)
def generate_invitation_code(db: db_dependency, current_user: Users = Depends(get_current_user)):
    house = _house(db, _member(db, current_user.id))
    code = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(9))
    expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    house.invitation_code = _digest(code)
    house.invitation_expires_at = expires_at
    db.commit()
    return InvitationResponse(invitation_code=code, expires_at=expires_at)


def _join(db: Session, user_id: int, code: str):
    member = _member(db, user_id)
    if member.house_id is not None:
        raise HTTPException(400, "User already belongs to a house")
    code = code.strip()
    if len(code) != 9 or not code.isascii() or not code.isalnum():
        raise HTTPException(404, "Invalid invitation code")

    # Vérifier l'échéance après la prise du verrou. Admission, consommation
    # et événement sont validés ensemble, même avec plusieurs workers.
    house = db.query(House).filter(House.invitation_code == _digest(code)).with_for_update().first()
    if (house is None or house.invitation_expires_at is None
            or house.invitation_expires_at <= datetime.now(timezone.utc)):
        raise HTTPException(404, "Invalid invitation code")

    house.revoke_invitation()
    member.house_id = house.id
    membership(db, member, joined=True)
    name = house.name
    db.commit()
    return {"message": f"Joined house {name} successfully"}


@router.post("/join")
def join_house(body: InvitationRequest, db: db_dependency, current_user: Users = Depends(get_current_user)):
    return _join(db, current_user.id, body.invitation_code)


@router.post("/join/{invitation_code}", deprecated=True)
def join_house_legacy(invitation_code: str, db: db_dependency, current_user: Users = Depends(get_current_user)):
    return _join(db, current_user.id, invitation_code)


@router.post("/leave")
def leave_house(db: db_dependency, current_user: Users = Depends(get_current_user)):
    member = _member(db, current_user.id)
    if member.house_id is not None:
        _house(db, member).revoke_invitation()
        membership(db, member, joined=False)
        member.house_id = None
    db.commit()
    return {"message": "Left house successfully"}
