"""Relevés et réglages partagés entre le PC et la version en ligne, enregistrés dans Google Drive.

Une copie locale est gardée sur le PC (data/releves.json, config.json) : elle sert de
secours si Google Drive est injoignable."""

from __future__ import annotations

import core
import drive

FICHIER = "donnees_energie.json"
# Réglages communs à tous les appareils (la clé API reste locale ou dans les secrets).
PARTAGES = ("compteurs",)
ANCIENS = ("dossier_drive", "compteur_suivi", "solaire", "reference")


def _local() -> tuple[dict, dict]:
    cfg = core.load_config()
    return core.load_readings(), {k: cfg[k] for k in (*PARTAGES, *ANCIENS) if k in cfg}


def charger() -> tuple[dict, dict, str | None]:
    """(relevés, réglages partagés, avertissement éventuel)."""
    avert = None
    try:
        d = drive.read_json(FICHIER)
        if d is None:  # première fois : on part des données du PC
            releves, reglages = _local()
        else:
            releves, reglages = d.get("releves", {}), d.get("reglages", {})
        if core.migrer(releves, reglages) or d is None:
            enregistrer(releves, reglages)
    except drive.DriveError:
        raise
    except Exception as e:
        if drive.en_ligne():
            raise drive.DriveError(f"Google Drive injoignable : {e}") from e
        releves, reglages = _local()
        core.migrer(releves, reglages)
        avert = "Google Drive injoignable : affichage de la copie enregistrée sur ce PC (lecture seule conseillée)."
    return releves, reglages, avert


def enregistrer(releves: dict, reglages: dict) -> None:
    partages = {k: reglages[k] for k in PARTAGES}
    drive.write_json(FICHIER, {"releves": releves, "reglages": partages})
    if not drive.en_ligne():  # copie de secours sur le PC
        core.save_readings(releves)
        local = core.load_config()
        for k in ANCIENS:
            local.pop(k, None)
        local.update(partages)
        core.save_config(local)
