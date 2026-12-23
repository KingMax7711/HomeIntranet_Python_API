"""Shared shopping list operations. Callers own the transaction."""
from fastapi import HTTPException

from models import House, ProductRecurrence, ShoppingList, ShoppingListItem


def lock_house(db, house_id):
    # Serialize list creation for this household, including simultaneous fridge requests.
    if not house_id or not db.query(House.id).filter_by(id=house_id).with_for_update(key_share=True).first():
        raise HTTPException(403, "House required")


def active_list(db, house_id):
    return db.query(ShoppingList).filter(
        ShoppingList.house_id == house_id,
        ShoppingList.status.in_(("preparation", "in_progress")),
    ).order_by(ShoppingList.id.desc()).with_for_update().first()


def require_no_list(db, house_id):
    lock_house(db, house_id)
    if active_list(db, house_id):
        raise HTTPException(400, "A shopping list is already in preparation or in progress for this house.")


def fresh_list(db, house_id, mall_id=None, exclude_product=None):
    shopping = ShoppingList(house_id=house_id, mall_id=mall_id, status="preparation")
    db.add(shopping)
    db.flush()
    recurring = db.query(ProductRecurrence.product_id).filter_by(house_id=house_id).distinct()
    for (product_id,) in recurring:
        if product_id != exclude_product:
            db.add(ShoppingListItem(shopping_list_id=shopping.id, product_id=product_id,
                                    quantity=1, status="pending"))
    return shopping
