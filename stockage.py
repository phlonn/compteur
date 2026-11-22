"""Relevés et réglages partagés entre le PC et la version en ligne, enregistrés dans Google Drive.

Une copie locale est gardée sur le PC (data/releves.json, config.json) : elle sert de
secours si Google Drive est injoignable."""

from __future__ import annotations

import core
import drive

FICHIER = "donnees_energie.json"
# Réglages communs à tous les appareils (la clé API reste locale ou dans les secrets).
PARTAGES = ("dossier_drive", "compteur_suivi", "solaire", "reference")


def charger() -> tuple[dict, dict, str | None]:
    """(relevés, réglages partagés, avertissement éventuel)."""
    try:
        d = drive.read_json(FICHIER)
        if d is None:  # première fois : on part des données du PC
            local = core.load_config()
            d = {"releves": core.load_readings(), "reglages": {k: local[k] for k in PARTAGES}}
            drive.write_json(FICHIER, d)
        return d.get("releves", {}), d.get("reglages", {}), None
    except drive.DriveError:
        raise
    except Exception as e:
        if drive.en_ligne():
            raise drive.DriveError(f"Google Drive injoignable : {e}") from e
        local = core.load_config()
        return core.load_readings(), {k: local[k] for k in PARTAGES}, (
            "Google Drive injoignable : affichage de la copie enregistrée sur ce PC (lecture seule conseillée)."
        )


def enregistrer(releves: dict, reglages: dict) -> None:
    drive.write_json(FICHIER, {"releves": releves, "reglages": {k: reglages[k] for k in PARTAGES}})
    if not drive.en_ligne():  # copie de secours sur le PC
        core.save_readings(releves)
        local = core.load_config()
        local.update({k: reglages[k] for k in PARTAGES})
        core.save_config(local)
