"""Contrat public des erreurs HTTP. Ne jamais recopier une exception ou une saisie."""
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send, Message

from log import api_log


# Compatibilité avec les routes historiques. Seuls ces libellés sont publics.
_MESSAGES = {
    "Not enough permissions": ("forbidden", "Tu n’as pas les droits nécessaires."),
    "Not authenticated": ("session_required", "Connecte-toi pour continuer."),
    "Identifiants invalides": ("invalid_credentials", "E-mail ou mot de passe incorrect."),
    "Email déja utilisé": ("email_taken", "Cette adresse e-mail est déjà utilisée."),
    "User not found": ("user_not_found", "Utilisateur introuvable."),
    "First name must be at least 2 characters long": ("first_name_short", "Le prénom doit contenir au moins 2 caractères."),
    "Last name must be at least 2 characters long": ("last_name_short", "Le nom doit contenir au moins 2 caractères."),
    "Current password is incorrect": ("wrong_password", "Le mot de passe actuel est incorrect."),
    "New password must be at least 6 characters long": ("password_short", "Le nouveau mot de passe doit contenir au moins 6 caractères."),
    "New password must be different from current password": ("password_unchanged", "Choisis un mot de passe différent de l’actuel."),
    "House not found": ("house_not_found", "Maison introuvable."),
    "User already belongs to a house": ("already_member", "Tu fais déjà partie d’une maison."),
    "This user is not in a house": ("not_member", "Cet utilisateur ne fait partie d’aucune maison."),
    "Invalid invitation code": ("invalid_invitation", "Ce code est invalide, expiré ou déjà utilisé. Demande une nouvelle invitation."),
    "Category must provide either 'id' or 'name'": ("category_required", "Choisis une catégorie ou indique son nom."),
    "Category name cannot be empty": ("category_name_required", "Indique le nom de la catégorie."),
    "Category not found": ("category_not_found", "Catégorie introuvable."),
    "Product must provide either 'id' or 'name'": ("product_required", "Choisis un produit ou indique son nom."),
    "Product name cannot be empty": ("product_name_required", "Indique le nom du produit."),
    "Product already exists": ("product_exists", "Ce produit existe déjà."),
    "Mall not found": ("store_not_found", "Magasin introuvable."),
    "Item price is deprecated. Price source of truth is products.default_price": ("price_on_product", "Modifie le prix depuis la fiche du produit."),
    "Shopping list not found": ("list_not_found", "Liste de courses introuvable."),
    "Old shopping list not found": ("previous_list_not_found", "Liste de courses précédente introuvable."),
    "No shopping list found for this house": ("no_list", "Aucune liste de courses dans cette maison."),
    "Shopping list is not completed yet": ("list_open", "Termine les courses avant de continuer."),
    "Shopping list item not found": ("item_not_found", "Cet article ne figure plus dans la liste."),
    "Fridge item not found": ("lot_not_found", "Ce lot est introuvable."),
    "Fridge not found": ("fridge_not_found", "Frigo introuvable."),
    "New fridge not found": ("target_not_found", "Frigo de destination introuvable."),
    "An opened container must stay separate": ("opened_lot", "Garde le produit entamé dans un lot séparé."),
    "Set the container to full before changing tracking mode": ("full_required", "Repasse le produit à « Neuf » avant de changer de mode."),
    "Finish one container at a time": ("one_at_a_time", "Termine un seul produit à la fois."),
    "Invalid quantity for available stock": ("insufficient_stock", "Vérifie la quantité disponible en stock."),
    "Quantity must be > 0": ("quantity_positive", "La quantité doit être supérieure à zéro."),
    "State requires visual tracking": ("visual_required", "Choisis le suivi à l’œil pour modifier l’état."),
    "Stock modified. Refresh the fridge.": ("stock_changed", "Le stock a changé. Actualise le frigo."),
    "Endpoint invalide": ("invalid_endpoint", "Abonnement push invalide."),
}

for code, message, aliases in [
    ("session_expired", "Ta session a expiré. Reconnecte-toi.", (
        "No refresh token", "Invalid refresh token", "Refresh token invalidated",
        "User not found for refresh", "Could not validate credentials", "Token version invalidated")),
    ("house_required", "Rejoins une maison pour continuer.", (
        "User is not in a house", "You don't seem to belong to a house", "House required", "Maison requise")),
    ("category_exists", "Cette catégorie existe déjà.", ("Category already exists", "Category with this name already exists")),
    ("product_not_found", "Produit introuvable.", ("Product not found", "Linked product not found")),
    ("fridge_forbidden", "Tu n’as pas accès à ce frigo.", ("You don't have access to this fridge", "You don't have access to the new fridge")),
    ("list_forbidden", "Tu n’as pas accès à cette liste.", (
        "Not enough permissions to access this shopping list", "User doesn't belong to the house of the shopping list",
        "You don't have access to this shopping list")),
    ("list_active", "Termine la liste en cours avant d’en créer une autre.", (
        "A shopping list is already in preparation or in progress for this house.",
        "The old shopping list is still in preparation or in progress. Please close it before creating a new one.")),
    ("no_active_list", "Aucune liste de courses active dans cette maison.", (
        "Active shopping list not found for the user's house", "No active shopping list found for the user's house",
        "No current shopping list found for this house")),
    ("no_completed_list", "Aucune liste terminée dans cette maison.", (
        "No closed shopping list found for this house", "No completed shopping list found for this house")),
]:
    _MESSAGES.update(dict.fromkeys(aliases, (code, message)))

# Messages métier français déjà destinés à l’utilisateur.
_PUBLIC = {
    "invalid_subscription": "Abonnement invalide",
    "expired_subscription": "Abonnement expiré",
    "unsupported_subscription": "Abonnement push invalide ou non pris en charge",
    "unsupported_push": "Service push non pris en charge",
    "invalid_push": "Requête push invalide",
    "push_unavailable": "Configuration push indisponible",
    "push_disabled": "Notifications push désactivées",
    "push_test_failed": "Envoi du test impossible",
    "push_rate_limit": "Attends 30 secondes avant un autre test",
    "device_paused": "Appareil en pause",
    "device_missing": "Appareil introuvable",
    "device_unsubscribed": "Appareil non abonné",
    "invalid_name": "Nom invalide",
    "invalid_update": "Modification invalide",
    "invalid_time": "Heure attendue au format HH:MM",
    "invalid_range": "Plage horaire invalide",
    "same_time": "Les deux heures doivent être différentes",
    "notification_missing": "Notification introuvable",
    "preferences_missing": "Aucune préférence",
    "invalid_preference": "Préférence invalide",
    "invalid_preferences": "Préférences invalides",
    "invalid_email": "Adresse email invalide",
    "consent_required": "Vous devez accepter les CGU et la politique de confidentialité pour vous inscrire",
    "password_short": "Le mot de passe doit contenir au moins 6 caractères",
    "name_required": "Le prénom et le nom de famille ne peuvent pas être vides",
    "catalogue_house_required": "Rejoins une maison pour utiliser le catalogue.",
    "invalid_selection": "Sélection invalide",
    "duplicate_item": "Article déjà présent dans cette catégorie.",
    "item_not_found": "Article introuvable",
    "store_not_found": "Magasin introuvable",
    "store_in_use": "Ce magasin est encore utilisé dans les courses.",
    "product_in_use": "Ce produit est encore utilisé dans la maison.",
    "duplicate_after_delete": "Cette suppression créerait des articles en double.",
    "recurrence_missing": "Récurrence introuvable",
    "list_closed": "Cette liste est déjà terminée.",
    "list_changed": "La liste de courses a changé. Vérifie les courses en cours.",
    "list_immutable": "Impossible de déplacer une ligne vers une autre liste.",
    "completed_list_missing": "Liste terminée introuvable.",
    "import_changed": "La liste a changé ou a déjà été rangée. Recharge la liste.",
    "update_required": "Actualise NestBoard pour utiliser le nouvel import.",
    "repeated_item": "Un article apparaît plusieurs fois.",
    "fridge_required": "Choisis un frigo de la maison.",
    "fridge_not_empty": "Déplace ou retire les produits avant de supprimer ce frigo.",
    "stock_changed": "Stock modifié. Recharge la liste.",
    "preferences_changed": "Le stock ou les préférences ont changé.",
    "state_changed": "L’état du produit a changé. Vérifie le stock.",
    "quantity_too_large": "Quantité trop grande.",
    "movement_missing": "Sortie de stock introuvable.",
    "exit_missing": "Sortie introuvable.",
    "movement_cancelled": "Cette sortie de stock a été annulée.",
    "movement_changed": "Cette sortie a déjà été annulée ou le lot a changé.",
    "invalid_item_status": "Choisis un état valide pour cet article.",
}
_MESSAGES.update({message: (code, message) for code, message in _PUBLIC.items()})

_DEFAULTS = {
    400: ("bad_request", "Vérifie les informations saisies."),
    401: ("session_required", "Connecte-toi pour continuer."),
    403: ("forbidden", "Tu n’as pas les droits nécessaires."),
    404: ("not_found", "Élément introuvable."),
    405: ("method_not_allowed", "Cette action n’est pas disponible."),
    409: ("conflict", "Les données ont changé. Actualise la page."),
    422: ("validation_error", "Vérifie les informations saisies."),
    429: ("rate_limited", "Trop de demandes. Patiente un instant."),
    500: ("server_error", "NestBoard a rencontré un problème. Réessaie plus tard."),
}


def _response(status, code, message, *, detail=None, headers=None, **extra):
    # detail reste une chaîne ou une liste de problèmes pour les anciens clients.
    response = JSONResponse(
        {"code": code, "message": message, "detail": detail if detail is not None else message, **extra},
        status_code=status, headers=headers,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


async def http_error(request: Request, exc: HTTPException):
    status = exc.status_code
    if status < 400:  # notamment les synchronisations 304 avec ETag
        return await http_exception_handler(request, exc)
    public = _MESSAGES.get(exc.detail) if isinstance(exc.detail, str) else None
    default = _DEFAULTS[500] if status >= 500 else _DEFAULTS[400]
    return _response(status, *(public or _DEFAULTS.get(status, default)), headers=exc.headers)


_FIELDS = {
    "username": "E-mail", "email": "E-mail", "password": "Mot de passe",
    "current_password": "Mot de passe actuel", "new_password": "Nouveau mot de passe",
    "first_name": "Prénom", "last_name": "Nom", "name": "Nom", "quantity": "Quantité",
    "default_price": "Prix", "expiration_date": "Date de péremption", "comment": "Commentaire",
    "product_id": "Produit", "mall_id": "Magasin", "category_id": "Catégorie",
    "fridge_id": "Frigo", "digest_time": "Heure du point frigo", "items": "Articles",
}
_RULES = {
    "missing": "Champ obligatoire.", "string_too_short": "Texte trop court.",
    "string_too_long": "Texte trop long.", "int_parsing": "Saisis un nombre entier.",
    "int_type": "Saisis un nombre entier.", "int_from_float": "Saisis un nombre entier.",
    "float_parsing": "Saisis un nombre.", "greater_than": "Valeur trop petite.",
    "greater_than_equal": "Valeur trop petite.", "less_than": "Valeur trop grande.",
    "less_than_equal": "Valeur trop grande.", "date_from_datetime_parsing": "Date invalide.",
    "json_invalid": "Requête illisible.", "literal_error": "Choix invalide.",
}


async def validation_error(request: Request, exc: RequestValidationError):
    # loc peut elle-même contenir des clés envoyées par le client.
    issues = []
    for error in exc.errors()[:20]:
        loc = error.get("loc", ())
        field = loc[-1] if loc and loc[-1] in _FIELDS else None
        source = loc[0] if loc and loc[0] in ("body", "query", "path", "header", "cookie") else "body"
        kind = error.get("type")
        rule = _RULES.get(kind, "Valeur invalide.")
        issues.append({
            "loc": [source, field] if field else [source],
            "type": kind if kind in _RULES else "invalid",
            "msg": f"{_FIELDS[field]} — {rule}" if field else rule,
        })
    message = issues[0]["msg"] if issues else _DEFAULTS[422][1]
    return _response(422, "validation_error", message, detail=issues)


class UnexpectedErrorMiddleware:
    """Intercepter avant ServerErrorMiddleware, qui relance et journalise l’exception brute."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def track(message: Message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, track)
        except Exception as exc:
            reference = uuid4().hex
            api_log("http.unexpected", level="ERROR", correlation_id=reference, data={
                "exception": type(exc).__name__, "route": getattr(scope.get("route"), "path", None),
                "method": scope["method"],
            })
            if started:
                # Ne jamais envoyer une seconde réponse si un flux a déjà commencé.
                raise RuntimeError("Réponse interrompue " + reference) from None
            await _response(500, *_DEFAULTS[500], reference=reference)(scope, receive, send)


def install_error_handlers(app: FastAPI):
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_middleware(UnexpectedErrorMiddleware)
