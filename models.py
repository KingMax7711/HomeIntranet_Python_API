from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import ForeignKeyConstraint, LargeBinary
from sqlalchemy import CheckConstraint, UniqueConstraint, Boolean, Column, Float, ForeignKey, Integer, BigInteger, Index, Null, String, Date, DateTime, Time, func, null, text
from database import Base

class Users(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    # Real Information
    first_name = Column(String, index=True)
    last_name = Column(String, index=True)
    email = Column(String, index=True, unique=True)
    password = Column(String)
    inscription_date = Column(Date, index=True, nullable=True)

    # Utility Information
    house_id = Column(Integer, ForeignKey("houses.id"), nullable=True)

    # Admin
    privileges = Column(String, index=True, nullable=False, server_default="user") # Owner / user
    # Version des refresh tokens : incrémentée pour invalider tous les anciens
    token_version = Column(Integer, default=0, nullable=False, server_default="0")
    # CGU & Privacy Policy acceptance
    accepted_cgu = Column(Boolean, default=False, nullable=False, server_default="false")
    accepted_privacy = Column(Boolean, default=False, nullable=False, server_default="false")

class UserReleaseDiscovery(Base):
    __tablename__ = "user_release_discoveries"
    __table_args__ = (
        CheckConstraint("status IN ('seen', 'paused', 'completed')", name="ck_discovery_status"),
        CheckConstraint("step_id IS NULL OR status = 'paused'", name="ck_discovery_step"),
        CheckConstraint("revision > 0", name="ck_discovery_revision"),
    )

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    release_key = Column(String(64), primary_key=True)
    status = Column(String(12), nullable=False)
    step_id = Column(String(64), nullable=True)
    revision = Column(Integer, nullable=False, server_default="1")
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class House(Base):
    __tablename__ = "houses"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    fridge_tracking_started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    invitation_expires_at = Column(DateTime(timezone=True), nullable=True)
    # Empreinte du code à usage unique. Une échéance absente invalide les anciens codes.
    invitation_code = Column(String, index=True, unique=True, nullable=True)

    def revoke_invitation(self) -> None:
        self.invitation_code = None
        self.invitation_expires_at = None


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (UniqueConstraint("house_id", "name", name="uq_categories_house_name"),)
    house_id = Column(Integer, ForeignKey("houses.id", name="fk_categories_house"), nullable=False, index=True)

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)

class Mall(Base):
    __tablename__ = "malls"
    house_id = Column(Integer, ForeignKey("houses.id", name="fk_malls_house"), nullable=False, index=True)

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    location = Column(String, nullable=True)

class Product(Base):
    __tablename__ = "products"
    house_id = Column(Integer, ForeignKey("houses.id", name="fk_products_house"), nullable=False, index=True)

    __table_args__ = (
        Index(
            "uq_products_name_category_notnull",
            "house_id",
            "name",
            "category_id",
            unique=True,
            postgresql_where=text("category_id IS NOT NULL"),
        ),
        Index(
            "uq_products_name_category_null",
            "house_id",
            "name",
            unique=True,
            postgresql_where=text("category_id IS NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, index=True)
    default_price = Column(Float, nullable=True)
    comment = Column(String, nullable=True)
    category_id = Column(Integer, ForeignKey("categories.id"), nullable=True)
    fridge_product = Column(Boolean, default=False, nullable=False, server_default="false") # Permet de préciser qu'un produit ira dans le frigo ou non.

class ShoppingList(Base):
    __tablename__ = "shopping_lists"

    id = Column(Integer, primary_key=True, index=True)
    house_id = Column(Integer, ForeignKey("houses.id"), nullable=False)
    mall_id = Column(Integer, ForeignKey("malls.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    closed_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String, index=True, nullable=False, server_default="preparation") # preparation / in_progress / completed
    total = Column(Float, nullable=True)
    version = Column(Integer, default=1, nullable=False, server_default="1") # Incrémentée à chaque modification 

class ShoppingListItem(Base):
    __tablename__ = "shopping_list_items"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    shopping_list_id = Column(Integer, ForeignKey("shopping_lists.id"), nullable=False)
    affected_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    added_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    custom_sort_index = Column(Integer, nullable=True) # Permet de fixer l'ordre des produits dans la liste
    in_promotion = Column(Boolean, default=False, nullable=False, server_default="false")
    need_coupons = Column(Boolean, default=False, nullable=False, server_default="false")
    quantity = Column(Integer, default=1, nullable=False, server_default="1")
    status = Column(String, index=True, nullable=False, server_default="pending") # pending / found / not_found / given_up
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    comment = Column(String, nullable=True)

class ProductRecurrence(Base):
    __tablename__ = "product_recurrences"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    house_id = Column(Integer, ForeignKey("houses.id"), nullable=False)

class Fridge(Base):
    __tablename__ = "fridges"

    id = Column(Integer, primary_key=True, index=True)
    house_id = Column(Integer, ForeignKey("houses.id"), nullable=False)
    name = Column(String, index=True)
    main = Column(Boolean, default=False, nullable=False, server_default="false") # Permet de préciser que c'est le frigo principal de la maison (celui qui apparaît par défaut dans l'app)

class FridgeImport(Base):
    __tablename__ = "fridge_imports"
    __table_args__ = (
        UniqueConstraint("shopping_list_item_id", name="uq_fridge_import_item"),
        CheckConstraint("purchased_quantity > 0 AND units_per_package > 0", name="ck_import_quantity"),
        CheckConstraint(
            "(status = 'ignored' AND imported_quantity = 0) OR "
            "(status = 'imported' AND imported_quantity = purchased_quantity * units_per_package)",
            name="ck_import_result",
        ),
    )

    id = Column(Integer, primary_key=True)
    shopping_list_item_id = Column(Integer, ForeignKey("shopping_list_items.id"), nullable=False)
    processed_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    status = Column(String(16), nullable=False)
    purchased_quantity = Column(Integer, nullable=False)
    units_per_package = Column(Integer, nullable=False)
    imported_quantity = Column(Integer, nullable=False)
    processed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class FridgeItem(Base):
    __tablename__ = "fridge_items"

    id = Column(Integer, primary_key=True, index=True)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    fridge_id = Column(Integer, ForeignKey("fridges.id"), nullable=False)
    quantity = Column(Integer, default=1, nullable=False, server_default="1")
    added_at = Column(DateTime(timezone=True), server_default=func.now())
    expiration_date = Column(Date, nullable=True)
    source = Column(String, nullable=True) # Permet de préciser la source du produit (manual | shopping_list)
    comment = Column(String, nullable=True)
    tracking_mode = Column(String(20), nullable=False, default="unit", server_default="unit")
    consumption_state = Column(String(20), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    import_id = Column(Integer, ForeignKey("fridge_imports.id", name="fk_fridge_item_import"), nullable=True)
    archived_at = Column(DateTime(timezone=True), nullable=True)
    version = Column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}


class FridgeProductPreference(Base):
    __tablename__ = "fridge_product_preferences"
    __table_args__ = (
        UniqueConstraint("house_id", "product_id", name="uq_fridge_preference_house_product"),
        CheckConstraint("tracking_mode IN ('unit', 'visual')", name="ck_fridge_preference_mode"),
        CheckConstraint("units_per_package > 0", name="ck_fridge_preference_units"),
        CheckConstraint("minimum_quantity >= 0", name="ck_fridge_preference_minimum"),
    )

    id = Column(Integer, primary_key=True)
    house_id = Column(Integer, ForeignKey("houses.id", ondelete="CASCADE"), nullable=False)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False)
    default_fridge_id = Column(Integer, ForeignKey("fridges.id", ondelete="SET NULL"), nullable=True)
    tracking_mode = Column(String(20), nullable=False, default="unit", server_default="unit")
    units_per_package = Column(Integer, nullable=False, default=1, server_default="1")
    suggest_restock = Column(Boolean, nullable=False, default=True, server_default="true")
    minimum_quantity = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class FridgeMovement(Base):
    __tablename__ = "fridge_movements"
    __table_args__ = (
        Index("ix_fridge_movements_house_id_id", "house_id", "id"),
        UniqueConstraint("reversed_movement_id", name="uq_fridge_movement_undo"),
    )

    id = Column(Integer, primary_key=True)
    house_id = Column(Integer, ForeignKey("houses.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    fridge_item_id = Column(Integer, ForeignKey("fridge_items.id", ondelete="SET NULL"), index=True)
    product_id = Column(Integer, ForeignKey("products.id", ondelete="SET NULL"))
    product_name = Column(String, nullable=False)
    action = Column(String(24), nullable=False)
    quantity_delta = Column(Integer, nullable=False)
    previous_state = Column(JSONB)
    new_state = Column(JSONB)
    reversed_movement_id = Column(Integer, ForeignKey("fridge_movements.id"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_house_created", "house_id", "created_at", "id"),
        UniqueConstraint("house_id", "type", "event_key", name="uq_notifications_house_event"),
    )

    id = Column(Integer, primary_key=True)
    house_id = Column(Integer, ForeignKey("houses.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    module = Column(String(50), nullable=False)
    type = Column(String(100), nullable=False)
    event_key = Column(String, nullable=True)
    title = Column(String, nullable=False)
    message = Column(String, nullable=False)
    # Destination interne et identifiants de contexte, sans URL libre.
    target = Column(String(80), nullable=True)
    payload = Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)


class NotificationRecipient(Base):
    __tablename__ = "notification_recipients"
    __table_args__ = (
        Index("ix_notification_inbox", "user_id", "dismissed_at", "notification_id"),
    )

    notification_id = Column(Integer, ForeignKey("notifications.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    read_at = Column(DateTime(timezone=True))
    dismissed_at = Column(DateTime(timezone=True))


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    type = Column(String(100), primary_key=True)
    enabled = Column(Boolean, nullable=False, server_default="true")


class NotificationDelivery(Base):
    # La purge des notifications conserve la mémoire des alertes des lots actifs.
    __tablename__ = "notification_deliveries"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    fridge_item_id = Column(Integer, ForeignKey("fridge_items.id", ondelete="CASCADE"), primary_key=True, index=True)
    expiration_date = Column(Date, primary_key=True)
    urgency = Column(String(40), primary_key=True)
    delivered_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SchedulerRun(Base):
    __tablename__ = "scheduler_runs"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'completed', 'failed')", name="ck_scheduler_run_status"),
    )

    job_name = Column(String(100), primary_key=True)
    run_date = Column(Date, primary_key=True)
    status = Column(String(20), nullable=False, server_default="running")
    started_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at = Column(DateTime(timezone=True))
    error_code = Column(String(100))


class NotificationSchedule(Base):
    __tablename__ = "notification_schedules"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    digest_time = Column(Time, nullable=False, server_default="08:00:00")


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        UniqueConstraint("endpoint_hash", name="uq_push_subscription_endpoint"),
        UniqueConstraint("user_id", "id", name="uq_push_subscription_owner"),
        CheckConstraint("octet_length(endpoint_hash) = 32", name="ck_push_endpoint_hash"),
        CheckConstraint("octet_length(subscription_encrypted) > 0", name="ck_push_subscription_data"),
        CheckConstraint("length(trim(device_name)) > 0", name="ck_push_device_name"),
        CheckConstraint("NOT enabled OR revoked_at IS NULL", name="ck_push_subscription_revoked"),
    )

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # Empreinte de l'endpoint pour la déduplication. Le service devra chiffrer
    # l'abonnement complet (endpoint, p256dh et auth) avant toute écriture.
    endpoint_hash = Column(LargeBinary, nullable=False)
    subscription_encrypted = Column(LargeBinary, nullable=False)
    device_name = Column(String(80), nullable=False)
    enabled = Column(Boolean, nullable=False, server_default="false")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))


class PushPreference(Base):
    __tablename__ = "push_preferences"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    type = Column(String(100), primary_key=True)
    enabled = Column(Boolean, nullable=False, server_default="false")


class PushSettings(Base):
    __tablename__ = "push_settings"
    __table_args__ = (
        CheckConstraint("quiet_start <> quiet_end", name="ck_push_quiet_hours"),
    )

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    hide_content = Column(Boolean, nullable=False, server_default="true")
    quiet_enabled = Column(Boolean, nullable=False, server_default="false")
    quiet_start = Column(Time, nullable=False, server_default="22:00:00")
    quiet_end = Column(Time, nullable=False, server_default="07:30:00")


class PushDelivery(Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (
        # Un envoi appartient au propriétaire de l'appareil, même sans entrée dans la boîte interne.
        ForeignKeyConstraint(
            ["user_id", "subscription_id"], ["push_subscriptions.user_id", "push_subscriptions.id"],
            name="fk_push_delivery_owner", ondelete="CASCADE",
        ),
        UniqueConstraint("notification_id", "subscription_id", name="uq_push_delivery_device"),
        CheckConstraint("attempts >= 0", name="ck_push_delivery_attempts"),
        CheckConstraint("expires_at > created_at", name="ck_push_delivery_expiry"),
        CheckConstraint(
            "status IN ('pending', 'sending', 'accepted', 'failed', 'expired', 'cancelled')",
            name="ck_push_delivery_status",
        ),
        CheckConstraint("(status = 'accepted') = (accepted_at IS NOT NULL)", name="ck_push_delivery_accepted"),
        CheckConstraint("(status = 'sending') = (lease_until IS NOT NULL)", name="ck_push_delivery_lease"),
        Index("ix_push_delivery_owner", "user_id", "subscription_id"),
        Index("ix_push_delivery_pending", "next_attempt_at", "id", postgresql_where=text("status = 'pending'")),
        Index("ix_push_delivery_sending", "lease_until", postgresql_where=text("status = 'sending'")),
    )

    id = Column(Integer, primary_key=True)
    notification_id = Column(Integer, ForeignKey("notifications.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, nullable=False)
    subscription_id = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, server_default="pending")
    attempts = Column(Integer, nullable=False, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    lease_until = Column(DateTime(timezone=True))
    expires_at = Column(DateTime(timezone=True), nullable=False)
    # Acceptation par le fournisseur, sans garantie de lecture sur le téléphone.
    accepted_at = Column(DateTime(timezone=True))
    error_code = Column(String(80))
