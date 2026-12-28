"""Événements métier publiés dans la transaction de l'action d'origine."""
from uuid import uuid4

from sqlalchemy import func, select, update

from models import (Fridge, FridgeItem, FridgeProductPreference, Notification,
                    NotificationRecipient, Product, PushDelivery, ShoppingListItem, Users)
from notification_service import publish


def membership(db, member, *, joined, moderator_id=None):
    name = (member.first_name or "").strip() or "Un membre"
    recipients = None
    if moderator_id is not None:
        recipients = db.scalars(select(Users.id).where(
            Users.house_id == member.house_id, Users.id != moderator_id
        )).all()
    publish(db, house_id=member.house_id, actor_id=member.id, recipient_ids=recipients,
            kind="house.joined" if joined else "house.left",
            title="Nouveau membre" if joined else "Départ d’un membre",
            message=f"{name} a rejoint la maison." if joined else f"{name} a quitté la maison.",
            event_key=str(uuid4()))


def shopping_event(db, user, shopping):
    name = (user.first_name or "").strip() or "Un membre"
    history = False
    if shopping.status == "preparation":
        kind, title = "shopping.created", "Nouvelle liste de courses"
        message = f"{name} a créé la liste n° {shopping.id}. Tu peux y ajouter des articles."
    elif shopping.status == "in_progress":
        kind, title = "shopping.started", "Courses commencées"
        message = f"{name} a commencé les courses de la liste n° {shopping.id}."
    else:
        kind, title = "shopping.completed", "Courses terminées"
        db.flush()
        history = db.scalar(select(ShoppingListItem.id).join(Product).where(
            ShoppingListItem.shopping_list_id == shopping.id,
            ShoppingListItem.status == "found", ShoppingListItem.quantity > 0,
            Product.fridge_product.is_(True),
        ).limit(1)) is None
        message = f"{name} a terminé la liste n° {shopping.id}."
        if not history:
            message += " Des produits sont à ranger au frigo."
    publish(db, house_id=shopping.house_id, actor_id=user.id, kind=kind,
            event_key=str(shopping.id), title=title, message=message,
            resource_ids=[shopping.id], history=history)


def low_stock(db, user, movement):
    db.flush()
    # Un contenant presque fini reste en stock, mais ne constitue plus une réserve.
    lots = db.execute(select(FridgeItem.id, FridgeItem.quantity, FridgeItem.consumption_state)
                      .join(Fridge).where(Fridge.house_id == user.house_id,
                                          FridgeItem.product_id == movement.product_id,
                                          FridgeItem.archived_at.is_(None))
                      .order_by(FridgeItem.id)).all()
    remaining = sum(qty - int(state == "low") for _, qty, state in lots)
    previous = movement.previous_state
    decrease = 1 if movement.action == "state_change" else -movement.quantity_delta
    if previous["state"] == "low":
        decrease -= 1
    threshold = db.scalar(select(FridgeProductPreference.minimum_quantity).where(
        FridgeProductPreference.house_id == user.house_id,
        FridgeProductPreference.product_id == movement.product_id,
    )) or 0
    if not remaining <= threshold < remaining + decrease:
        return
    ids = [row.id for row in lots]
    if not ids:
        message = "Il n’en reste plus dans la maison."
    elif remaining == 0:
        message = "Il ne reste que des contenants presque finis."
    else:
        message = f"Le seuil de {threshold} est atteint. Quantité restante dans la maison : {remaining}."
    publish(db, house_id=user.house_id, actor_id=user.id, kind="fridge.item",
            event_key=str(movement.id), title=f"Stock faible · {movement.product_name}",
            message=message, resource_ids=ids)


def cancel_stock_alert(db, event):
    """Conserver la trace de la sortie sans laisser une alerte active après annulation."""
    alert_id = db.scalar(update(Notification).where(
        Notification.house_id == event.house_id, Notification.type == "fridge.item",
        Notification.event_key == str(event.id), Notification.actor_id == event.user_id,
    ).values(title=f"Sortie annulée · {event.product_name}",
             message="Le stock a été rétabli après cette alerte.",
             target="fridge.home", payload={}).returning(Notification.id))
    if alert_id is not None:
        db.execute(update(PushDelivery).where(
            PushDelivery.notification_id == alert_id,
            PushDelivery.status.in_(("pending", "sending")),
        ).values(status="cancelled", lease_until=None, error_code="STOCK_RESTORED"))
        db.execute(update(NotificationRecipient).where(
            NotificationRecipient.notification_id == alert_id,
            NotificationRecipient.read_at.is_(None),
        ).values(read_at=func.now()))
