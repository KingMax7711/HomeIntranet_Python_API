"""Générer une fois par environnement, hors du dépôt et du contexte Docker."""
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet
from py_vapid import Vapid02


def generate(path: Path):
    path = path.resolve()
    if path.is_relative_to(Path(__file__).resolve().parent):
        raise ValueError("Choisir un fichier hors du dépôt")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    vapid = Vapid02()
    vapid.generate_keys()
    keys = {
        "vapid_private": vapid.private_pem().decode("ascii"),
        "encryption_key": Fernet.generate_key().decode("ascii"),
    }
    with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as output:
        json.dump(keys, output)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    generate(parser.parse_args().file)
