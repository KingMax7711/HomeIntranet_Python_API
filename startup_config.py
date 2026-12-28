"""Contrôles communs au démarrage direct et à l'image Docker."""
import os


class StartupConfigurationError(RuntimeError):
    """Une variable indispensable au démarrage est absente ou vide."""


def require_setting(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise StartupConfigurationError(f"{name} est absente ou vide.")
    # Ne jamais normaliser une clé existante ni le mot de passe initial.
    return value


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    try:
        # Le mot de passe initial dépend de la présence de comptes en base.
        require_setting("SECRET_KEY")
    except StartupConfigurationError as exc:
        raise SystemExit(str(exc)) from None
