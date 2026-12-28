"""Suggestions génériques, jamais dérivées des catalogues des utilisateurs."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from auth import db_dependency
from models import Category, House, Product
from shopping.catalogue import HouseId


router = APIRouter(prefix="/catalogue", tags=["catalogue"])
# Les codes sont stables, le booléen suggère le rangement au frigo.
GROUPS = {
    "frais": ("Produits frais", True, (
        "Lait", "Beurre", "Yaourts", "Crème fraîche",
        "Fromage", "Mozzarella", "Fromage blanc", "Emmental râpé",
        "Feta", "Chèvre frais", "Mascarpone", "Desserts lactés",
    )),
    "primeur": ("Fruits et légumes", False, (
        "Pommes", "Bananes", "Tomates", "Pommes de terre",
        "Oignons", "Oranges", "Citrons", "Poires",
        "Avocats", "Ail", "Échalotes", "Kiwis",
    )),
    "legumes": ("Légumes frais", True, (
        "Salade", "Carottes", "Courgettes", "Concombres",
        "Brocoli", "Poireaux", "Champignons", "Haricots verts",
        "Radis", "Épinards", "Chou-fleur", "Poivrons",
    )),
    "viandes": ("Viandes et poissons", True, (
        "Jambon blanc", "Blancs de poulet", "Steaks hachés", "Lardons",
        "Escalopes de dinde", "Saucisses", "Bacon", "Saumon fumé",
        "Pavés de saumon", "Filets de cabillaud", "Crevettes", "Surimi",
    )),
    "epicerie": ("Épicerie", False, (
        "Riz", "Pâtes", "Farine", "Sucre",
        "Huile d’olive", "Sel", "Poivre", "Vinaigre",
        "Semoule", "Lentilles", "Bouillon de légumes", "Levure chimique",
    )),
    "conserves": ("Conserves et bocaux", False, (
        "Thon", "Sardines", "Maïs", "Petits pois",
        "Pois chiches", "Haricots rouges", "Tomates pelées", "Concentré de tomates",
        "Sauce tomate", "Cornichons", "Olives", "Compote",
    )),
    "matin": ("Petit-déjeuner et goûter", False, (
        "Pain", "Pain de mie", "Brioche", "Biscottes",
        "Céréales", "Flocons d’avoine", "Confiture", "Miel",
        "Pâte à tartiner", "Biscuits", "Chocolat noir", "Fruits secs",
    )),
    "boissons": ("Boissons", False, (
        "Eau", "Jus d’orange", "Café", "Thé",
        "Eau gazeuse", "Jus de pomme", "Sirop de menthe", "Limonade",
        "Cola", "Tisane", "Chocolat en poudre", "Boisson à l’avoine",
    )),
    "hygiene": ("Hygiène", False, (
        "Dentifrice", "Savon", "Shampoing", "Papier toilette",
        "Gel douche", "Brosses à dents", "Déodorant", "Mouchoirs",
        "Cotons", "Après-shampoing", "Protections périodiques", "Rasoirs",
    )),
    "entretien": ("Entretien", False, (
        "Lessive", "Liquide vaisselle", "Éponges", "Sacs poubelle",
        "Essuie-tout", "Tablettes lave-vaisselle", "Nettoyant multi-usage", "Vinaigre blanc",
        "Bicarbonate de soude", "Papier cuisson", "Film alimentaire", "Papier aluminium",
    )),
}
NAMES = {item for _, _, items in GROUPS.values() for item in items}


def existing_names(db, house):
    return {name.strip().casefold() for name in db.scalars(
        select(Product.name).where(Product.house_id == house)) if name}


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[str] = Field(min_length=1, max_length=len(NAMES))


@router.get("/starter")
def suggestions(house: HouseId, db: db_dependency):
    existing = existing_names(db, house)
    return [{"code": code, "label": label, "fridge": fridge, "items": items,
             "existing": [item for item in items if item.casefold() in existing]}
            for code, (label, fridge, items) in GROUPS.items()]


@router.post("/starter")
def populate(selection: Selection, house: HouseId, db: db_dependency):
    selected = set(selection.items)
    if not selected.issubset(NAMES):
        raise HTTPException(422, "Sélection invalide")
    # Revérifier les articles après verrouillage si un autre membre vient de valider.
    db.execute(select(House.id).where(House.id == house).with_for_update()).scalar_one()
    names = existing_names(db, house)
    added = 0
    for label, fridge, items in GROUPS.values():
        pending = [item.lower() for item in items if item in selected and item.casefold() not in names]
        if not pending:
            continue
        category = label.lower()
        db.execute(insert(Category).values(house_id=house, name=category)
                   .on_conflict_do_nothing(constraint="uq_categories_house_name"))
        category_id = db.scalar(select(Category.id).where(
            Category.name == category, Category.house_id == house))
        rows = [dict(name=name, house_id=house, category_id=category_id, fridge_product=fridge)
                for name in pending]
        added += len(db.scalars(insert(Product).values(rows)
                               .on_conflict_do_nothing().returning(Product.id)).all())
        names.update(name.casefold() for name in pending)
    db.commit()
    return {"added": added}
