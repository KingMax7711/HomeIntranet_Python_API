"""Règles partagées entre publication, planificateur et traitement des push."""
import os

ZONE = "Europe/Paris"

# Durée maximale depuis l'événement. Les courses en cours deviennent vite obsolètes.
PUSH_TTL = {
    "house.joined": 6 * 3600,
    "house.left": 6 * 3600,
    "shopping.created": 3600,
    "shopping.started": 15 * 60,
    "shopping.completed": 2 * 3600,
    "fridge.item": 3600,
    "fridge.expiry": 4 * 3600,
    "fridge.expired": 4 * 3600,
}


def push_enabled():
    return os.getenv("WEB_PUSH_ENABLED", "").lower() == "true"
