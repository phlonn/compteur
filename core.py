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

# Électricité : deux index jour / nuit en kWh. Eau et gaz : un seul index en m³
# (enregistré sous « index » dans les relevés et dans le relevé officiel).
TYPES = {
    "elec": {"icone": "⚡", "unite": "kWh", "libelle": "Compteur bi-horaire", "fichier": "Compteur"},
    "eau": {"icone": "💧", "unite": "m³", "libelle": "Compteur d'eau", "fichier": "Eau"},
    "gaz": {"icone": "🔥", "unite": "m³", "libelle": "Compteur de gaz", "fichier": "Gaz"},
    # Décompteur sur la chaudière : sans unité physique, il sert seulement à répartir le gaz
    # entre les appartements (part de chacun = son avance / l'avance des deux).
    "calo": {"icone": "🌡️", "unite": "unités", "libelle": "Décompteur calorimétrique", "fichier": "Calo"},
    # Décompteur d'eau de l'appartement 31 ; le 33 = compteur principal − décompteur.
    "deceau": {"icone": "💧", "unite": "m³", "libelle": "Décompteur d'eau", "fichier": "Eau31"},
}


def type_de(c: dict) -> str:
    return c.get("type", "elec")


def simple(c: dict) -> bool:
    """Vrai pour un compteur à un seul index (eau, gaz)."""
    return type_de(c) != "elec"


def nouveau_compteur(id_: str, nom: str, dossier: str, numero: str = "", solaire: bool = False,
                     type_: str = "elec") -> dict:
    ref = {"date": "", "index_jour": None, "index_nuit": None} if type_ == "elec" else {"date": "", "index": None}
    return {"id": id_, "type": type_, "nom": nom, "dossier_drive": dossier, "compteur_suivi": numero,
            "solaire": solaire, "reference": ref}


def reference(c: dict) -> dict | None:
    """Relevé officiel du compteur sous la forme {date, index_jour, index_nuit}, ou None s'il est incomplet.
    Pour l'eau et le gaz, l'index unique est mis dans index_jour (et 0 en nuit) pour les calculs."""
    r = c.get("reference") or {}
    if simple(c):
        r = {"date": r.get("date"), "index_jour": r.get("index"), "index_nuit": 0.0}
    if not r.get("date") or r.get("index_jour") is None or r.get("index_nuit") is None:
        return None
    return r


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
    for c in compteurs:
        if "type" not in c:
            c["type"] = "elec"
            change = True
    for type_, nom, dossier in (("eau", "Compteur eau", "Eau"), ("gaz", "Compteur gaz", "Gaz")):
        if not any(c["type"] == type_ for c in compteurs):
            ids = {c["id"] for c in compteurs}
            id_ = next(f"c{i}" for i in range(1, 100) if f"c{i}" not in ids)
            compteurs.append(nouveau_compteur(id_, nom, dossier, type_=type_))
            change = True
    if not any(c["type"] == "deceau" for c in compteurs):
        ids = {c["id"] for c in compteurs}
        id_ = next(f"c{i}" for i in range(1, 100) if f"c{i}" not in ids)
        compteurs.append(nouveau_compteur(id_, "Eau spa 31", "decompteur eau spa 31", type_="deceau"))
        change = True
    if not any(c["type"] == "calo" for c in compteurs):  # un décompteur par appartement
        for k in (1, 2):
            ids = {c["id"] for c in compteurs}
            id_ = next(f"c{i}" for i in range(1, 100) if f"c{i}" not in ids)
            compteurs.append(nouveau_compteur(id_, f"Calo appart. {k}", f"calo appart {k} spa", type_="calo"))
        change = True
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


def readings_frame(readings: dict[str, dict], simple: bool = False) -> pd.DataFrame:
    """Tableau des relevés. Compteur à un index (simple) : l'index est mis en colonne
    index_jour et la colonne index_nuit vaut 0, ce qui permet les mêmes calculs."""
    cols = ["id", "date", "index_jour", "index_nuit", "numero", "confiance", "remarque", "exclure", "nom"]
    if not readings:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(
        [
            {
                "id": fid,
                "date": pd.to_datetime(r["taken_at"]),
                "index_jour": r.get("index") if simple else r.get("index_jour"),
                "index_nuit": 0.0 if simple else r.get("index_nuit"),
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


def _index_par_jour(df: pd.DataFrame) -> pd.Series:
    """Index valide de chaque jour (le dernier relevé du jour), pour un compteur à un index."""
    ok = df[(~df["exclure"]) & df["index_jour"].notna()].sort_values("date")
    return ok.groupby(ok["date"].dt.normalize())["index_jour"].last()


def repartition(calo_a: pd.DataFrame, calo_b: pd.DataFrame, gaz: pd.DataFrame) -> tuple[pd.DataFrame, dict | None]:
    """Répartition entre deux appartements, d'après leurs décompteurs calorimétriques.

    Seuls les jours où les DEUX décompteurs ont été relevés servent de bornes : rien n'est
    interpolé. Entre deux de ces jours, la part de chaque appartement est sa chaleur
    consommée divisée par le total des deux. Le gaz de la période (si le compteur de gaz a
    aussi été relevé ces deux jours-là) est partagé selon ces parts.
    Renvoie (une ligne par période, total entre le premier et le dernier jour commun)."""
    ja, jb, jg = _index_par_jour(calo_a), _index_par_jour(calo_b), _index_par_jour(gaz)
    jours = sorted(set(ja.index) & set(jb.index))

    def ligne(d0, d1) -> dict:
        da, db = ja[d1] - ja[d0], jb[d1] - jb[d0]
        anomalie = da < 0 or db < 0
        pa = None if anomalie or da + db <= 0 else da / (da + db)
        g = jg[d1] - jg[d0] if d0 in jg.index and d1 in jg.index else None
        return {
            "debut": d0, "fin": d1, "jours": (d1 - d0).days,
            "calo_a": da, "calo_b": db,
            "part_a": pa, "part_b": None if pa is None else 1 - pa,
            "gaz": g,
            "gaz_a": None if g is None or pa is None else g * pa,
            "gaz_b": None if g is None or pa is None else g * (1 - pa),
            "anomalie": anomalie,
        }

    lignes = pd.DataFrame([ligne(d0, d1) for d0, d1 in zip(jours, jours[1:])])
    total = ligne(jours[0], jours[-1]) if len(jours) >= 2 else None
    return lignes, total


def repartition_depuis(calo_a: pd.DataFrame, calo_b: pd.DataFrame, gaz: pd.DataFrame, ref_date: str,
                       ref_gaz: float, ref_a: float | None = None, ref_b: float | None = None
                       ) -> tuple[pd.DataFrame | None, str | None]:
    """m³ de gaz de chaque appartement depuis le relevé officiel du gaz.

    Point de départ : l'index de gaz du relevé officiel et l'index des deux décompteurs ce
    jour-là (saisis dans les réglages, sinon photographiés ce jour-là). Chaque jour où le gaz
    et les deux décompteurs ont été photographiés donne une ligne : gaz consommé depuis le
    relevé officiel, partagé selon l'avance de chaque décompteur sur la même période.
    Renvoie (lignes, None) ou (None, explication si le point de départ manque)."""
    d0 = pd.Timestamp(ref_date).normalize()
    ja, jb, jg = _index_par_jour(calo_a), _index_par_jour(calo_b), _index_par_jour(gaz)
    a0 = ref_a if ref_a is not None else ja.get(d0)
    b0 = ref_b if ref_b is not None else jb.get(d0)
    if a0 is None or b0 is None:
        return None, "index des décompteurs au jour du relevé officiel inconnu"
    rows = []
    for d in sorted(set(ja.index) & set(jb.index) & set(jg.index)):
        if d <= d0:
            continue
        da, db, g = ja[d] - a0, jb[d] - b0, jg[d] - ref_gaz
        anomalie = da < 0 or db < 0
        pa = None if anomalie or da + db <= 0 else da / (da + db)
        rows.append({
            "date": d, "gaz": g, "calo_a": da, "calo_b": db,
            "part_a": pa, "part_b": None if pa is None else 1 - pa,
            "gaz_a": None if pa is None else g * pa, "gaz_b": None if pa is None else g * (1 - pa),
            "anomalie": anomalie,
        })
    return pd.DataFrame(rows), None


def eau_depuis(principal: pd.DataFrame, sous: pd.DataFrame, ref_date: str, ref_principal: float,
               ref_sous: float | None = None) -> tuple[pd.DataFrame | None, str | None]:
    """Eau de chaque appartement depuis le relevé officiel : le 31 a son décompteur,
    le 33 = consommation du compteur principal − celle du décompteur.

    Point de départ : index officiel du compteur principal et index du décompteur ce jour-là
    (saisi, sinon photographié ce jour-là). Une ligne par jour où les deux ont été photographiés."""
    d0 = pd.Timestamp(ref_date).normalize()
    jp, js = _index_par_jour(principal), _index_par_jour(sous)
    s0 = ref_sous if ref_sous is not None else js.get(d0)
    if s0 is None:
        return None, "index du décompteur au jour du relevé officiel inconnu"
    rows = []
    for d in sorted(set(jp.index) & set(js.index)):
        if d <= d0:
            continue
        total, a = jp[d] - ref_principal, js[d] - s0
        rows.append({"date": d, "total": total, "a": a, "b": total - a, "anomalie": a < 0 or total - a < 0})
    return pd.DataFrame(rows), None


def compare(ref: dict, cur: dict) -> dict:
    """Écart réel d'index entre deux relevés {date, index_jour, index_nuit}."""
    days = (pd.Timestamp(cur["date"]) - pd.Timestamp(ref["date"])).total_seconds() / 86400
    dj = cur["index_jour"] - ref["index_jour"]
    dn = cur["index_nuit"] - ref["index_nuit"]
    return {"jours": days, "jour_kwh": dj, "nuit_kwh": dn, "total_kwh": dj + dn}


def now_iso() -> str:
    return datetime.now(FUSEAU).replace(tzinfo=None).isoformat(timespec="seconds")
