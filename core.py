"""Stockage local des relevés et calcul des consommations."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

FUSEAU = ZoneInfo("Europe/Brussels")  # le serveur en ligne tourne en temps universel


def secret(name: str):
    """Valeur des secrets Streamlit (version en ligne), ou None sur le PC."""
    try:
        import streamlit as st

        return st.secrets.get(name)
    except Exception:
        return None


BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
PHOTOS_DIR = DATA_DIR / "photos"
READINGS_FILE = DATA_DIR / "releves.json"
CONFIG_FILE = BASE_DIR / "config.json"

# Les réglages de chaque compteur (dossier, n°, solaire, relevé ORES) sont dans « compteurs »,
# voir nouveau_compteur() ; seule la clé API est propre au PC.
DEFAULT_CONFIG = {"anthropic_api_key": ""}


def _digits(s: str | None) -> str:
    return "".join(c for c in (s or "") if c.isdigit())


# --- plusieurs compteurs ---------------------------------------------------------
# Chaque compteur : id stable, nom affiché, dossier Drive de ses photos, n° de série,
# panneaux solaires, relevé officiel ORES. Chaque relevé porte l'id de son compteur.

def nouveau_compteur(id_: str, nom: str, dossier: str, numero: str = "", solaire: bool = False) -> dict:
    return {"id": id_, "nom": nom, "dossier_drive": dossier, "compteur_suivi": numero, "solaire": solaire,
            "reference": {"date": "", "index_jour": None, "index_nuit": None}}


def compteur_du_numero(compteurs: list[dict], numero: str | None) -> dict | None:
    """Compteur dont le n° de série correspond à celui lu sur la photo."""
    got = _digits(numero)
    return next((c for c in compteurs if got and _digits(c.get("compteur_suivi")) == got), None)


def migrer(releves: dict, reglages: dict) -> bool:
    """Passe à la gestion de plusieurs compteurs (ancien format : un seul). Vrai si modifié."""
    change = False
    if "compteurs" not in reglages:
        c1 = nouveau_compteur("c1", "Compteur Ph.", reglages.get("dossier_drive") or "Compteur",
                              reglages.get("compteur_suivi", ""), bool(reglages.get("solaire")))
        c1["reference"] = reglages.get("reference") or c1["reference"]
        c2 = nouveau_compteur("c2", "Compteur Rob.", "Compteur 2", "496580-2012", True)
        for k in ("dossier_drive", "compteur_suivi", "solaire", "reference"):
            reglages.pop(k, None)
        reglages["compteurs"] = [c1, c2]
        change = True
    compteurs = reglages["compteurs"]
    for r in releves.values():
        if r.get("compteur"):
            continue
        c = compteur_du_numero(compteurs, r.get("numero_compteur")) or compteurs[0]
        r["compteur"] = c["id"]
        if c is not compteurs[0] and (r.get("remarque") or "").startswith("Autre compteur"):
            # c'était une photo « d'un autre compteur » : elle appartient maintenant à ce compteur
            r["remarque"] = r["remarque"].split(").", 1)[1].strip() if ")." in r["remarque"] else ""
            r["exclure"] = r.get("date_fiable") is False
        change = True
    return change


def auto_exclusion(record: dict, cfg: dict) -> str | None:
    """Raison d'exclure automatiquement un relevé, ou None."""
    wanted, got = _digits(cfg.get("compteur_suivi")), _digits(record.get("numero_compteur"))
    if wanted and got and got != wanted:
        return f"Autre compteur (n° {record['numero_compteur']})."
    if record.get("date_fiable") is False:
        return "Date de prise de vue inconnue : corrigez la date puis décochez « Exclure »."
    return None


# --- configuration -----------------------------------------------------------

def load_config() -> dict:
    if CONFIG_FILE.exists():
        return {**DEFAULT_CONFIG, **json.loads(CONFIG_FILE.read_text(encoding="utf-8"))}
    return dict(DEFAULT_CONFIG)


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


# --- relevés -------------------------------------------------------------------

def load_readings() -> dict[str, dict]:
    if READINGS_FILE.exists():
        return json.loads(READINGS_FILE.read_text(encoding="utf-8"))
    return {}


def save_readings(readings: dict[str, dict]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    READINGS_FILE.write_text(json.dumps(readings, indent=2, ensure_ascii=False), encoding="utf-8")


def readings_frame(readings: dict[str, dict]) -> pd.DataFrame:
    cols = ["id", "date", "index_jour", "index_nuit", "numero", "confiance", "remarque", "exclure", "nom"]
    if not readings:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(
        [
            {
                "id": fid,
                "date": pd.to_datetime(r["taken_at"]),
                "index_jour": r.get("index_jour"),
                "index_nuit": r.get("index_nuit"),
                "numero": r.get("numero_compteur") or "",
                "confiance": r.get("confiance", ""),
                "remarque": r.get("remarque", ""),
                "exclure": bool(r.get("exclure", False)),
                "nom": r.get("name", ""),
            }
            for fid, r in readings.items()
        ]
    )
    return df.sort_values("date").reset_index(drop=True)[cols]


# --- consommation --------------------------------------------------------------

def periods(df: pd.DataFrame, solaire: bool = False) -> pd.DataFrame:
    """Consommation entre deux relevés valides consécutifs.

    Avec des panneaux solaires sur un compteur qui tourne à l'envers, la différence
    est une consommation nette et peut être négative : ce n'est pas une anomalie."""
    ok = df[(~df["exclure"]) & df["index_jour"].notna() & df["index_nuit"].notna()].sort_values("date")
    rows = []
    prev = None
    for _, r in ok.iterrows():
        if prev is not None:
            days = (r["date"] - prev["date"]).total_seconds() / 86400
            dj = r["index_jour"] - prev["index_jour"]
            dn = r["index_nuit"] - prev["index_nuit"]
            if days > 0.01:
                rows.append(
                    {
                        "debut": prev["date"],
                        "fin": r["date"],
                        "jours": days,
                        "jour_kwh": dj,
                        "nuit_kwh": dn,
                        "total_kwh": dj + dn,
                        "fin_jour": r["index_jour"],
                        "fin_nuit": r["index_nuit"],
                        "anomalie": (not solaire) and (dj < 0 or dn < 0),
                    }
                )
        prev = r
    return pd.DataFrame(rows)


def compare(ref: dict, cur: dict) -> dict:
    """Écart réel d'index entre deux relevés {date, index_jour, index_nuit}."""
    days = (pd.Timestamp(cur["date"]) - pd.Timestamp(ref["date"])).total_seconds() / 86400
    dj = cur["index_jour"] - ref["index_jour"]
    dn = cur["index_nuit"] - ref["index_nuit"]
    return {"jours": days, "jour_kwh": dj, "nuit_kwh": dn, "total_kwh": dj + dn}


def now_iso() -> str:
    return datetime.now(FUSEAU).replace(tzinfo=None).isoformat(timespec="seconds")
