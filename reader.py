"""Lecture des index d'un compteur bi-horaire (jour/nuit) sur une photo, avec Claude."""

from __future__ import annotations

import base64
import io
from datetime import datetime
from typing import Literal, Optional

import anthropic
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

try:  # photos iPhone (HEIC)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

MODEL = "claude-opus-5-5"
MAX_SIDE = 2000  # px : assez pour lire les chiffres, léger à envoyer

SYSTEM = """Tu lis des photos de compteurs électriques bi-horaires (tarif jour / nuit), \
souvent mécaniques à rouleaux, parfois électroniques.

Repère les deux index :
- index JOUR (heures pleines) : souvent marqué par un soleil, « Jour », « HP », « HI », « T1 » ou le code 1.8.1 ;
- index NUIT (heures creuses) : souvent marqué par une lune, « Nuit », « HC », « LO », « T2 » ou le code 1.8.2.

Règles :
- Donne les valeurs en kWh. Sur un compteur à rouleaux, le dernier rouleau de couleur différente \
(souvent rouge ou entouré) ou séparé par une virgule est une décimale : place-la après la virgule.
- Si un rouleau est entre deux chiffres, prends le chiffre inférieur.
- Ne devine jamais : si un index est illisible ou absent de la photo, mets null.
- N'invente pas d'index d'injection : ignore les registres 2.8.x (production solaire), \
mais signale-les dans la remarque s'ils sont visibles.
- Relève aussi le numéro de série du compteur, imprimé après « № » (ex. 496597-2012), ou null s'il n'est pas lisible.
- La remarque est courte, en français."""


class Lecture(BaseModel):
    numero_compteur: Optional[str] = Field(description="Numéro de série imprimé après « № », ou null")
    index_jour: Optional[float] = Field(description="Index jour / heures pleines en kWh, ou null si illisible")
    index_nuit: Optional[float] = Field(description="Index nuit / heures creuses en kWh, ou null si illisible")
    confiance: Literal["haute", "moyenne", "basse"]
    remarque: str


SYSTEM_SIMPLE = """Tu lis des photos de compteurs {quoi} : un seul index de volume, en mètres cubes (m³).

Règles :
- Lis les rouleaux. Les rouleaux noirs (ou sur fond blanc) donnent les m³ entiers ; les rouleaux rouges \
(ou sur fond rouge, ou après une virgule) sont les décimales : place-les après la virgule \
(ex. 01234 noir puis 567 rouge = 1234,567 m³).
- Si un rouleau est entre deux chiffres, prends le chiffre inférieur.
- Ignore les petits cadrans à aiguille et l'étoile ou la roue de contrôle qui tourne : ne les ajoute pas à l'index.
- Ne devine jamais : si l'index est illisible ou absent de la photo, mets null.
- Relève aussi le numéro de série du compteur (souvent après « № », « N° » ou sous un code-barres), \
ou null s'il n'est pas lisible.
- La remarque est courte, en français."""

QUOI = {"eau": "d'eau", "gaz": "de gaz", "deceau": "d'eau (décompteur divisionnaire)"}

SYSTEM_CALO = """Tu lis des photos de décompteurs calorimétriques placés sur une chaudière de chauffage central. \
Ils servent seulement à répartir la consommation entre deux appartements : leur index est un nombre \
d'unités cumulées, sans unité physique à convertir.

Règles :
- Relève l'index cumulé principal tel qu'il est affiché (rouleaux ou écran), avec ses décimales s'il y en a \
(virgule, point décimal ou chiffres de couleur différente).
- Si l'écran affiche autre chose qu'un index cumulé (date, heure, test des segments, code d'erreur, \
température), mets l'index à null et dis dans la remarque ce qui est affiché.
- Si un rouleau est entre deux chiffres, prends le chiffre inférieur.
- Ne devine jamais : si un chiffre est illisible, mets null.
- Relève aussi le numéro de série du décompteur, ou null s'il n'est pas lisible.
- La remarque est courte, en français et mentionne l'unité ou le symbole affiché à côté de l'index, s'il y en a un."""


class LectureSimple(BaseModel):
    """Compteur à un seul index : eau, gaz (m³) ou décompteur calorimétrique (unités)."""
    numero_compteur: Optional[str] = Field(description="Numéro de série du compteur, ou null")
    index: Optional[float] = Field(description="Index affiché (décimales comprises), ou null si illisible")
    confiance: Literal["haute", "moyenne", "basse"]
    remarque: str


def _prepare(image_bytes: bytes) -> str:
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=90)
    return base64.standard_b64encode(out.getvalue()).decode("ascii")


def preparer_photo(image_bytes: bytes) -> tuple[bytes, datetime | None]:
    """Photo prise dans l'appli : remise à l'endroit, réduite à 3000 px, en JPEG.
    Renvoie aussi la date de prise de vue si l'appareil l'a indiquée (EXIF)."""
    img = Image.open(io.BytesIO(image_bytes))
    date = None
    try:
        s = img.getexif().get_ifd(0x8769).get(0x9003) or img.getexif().get(0x0132)  # DateTimeOriginal / DateTime
        date = datetime.strptime(str(s).strip(), "%Y:%m:%d %H:%M:%S") if s else None
    except Exception:
        pass
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((3000, 3000))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92)
    return out.getvalue(), date


def jpeg_avec_date(jpeg: bytes, date: datetime) -> bytes:
    """Inscrit la date du relevé dans l'EXIF : Drive et l'appli Android s'en servent comme date de prise de vue."""
    img = Image.open(io.BytesIO(jpeg))
    exif = Image.Exif()
    s = date.strftime("%Y:%m:%d %H:%M:%S")
    exif[0x0132] = s
    exif.get_ifd(0x8769)[0x9003] = s
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92, exif=exif)
    return out.getvalue()


def read_meter(image_bytes: bytes, api_key: str | None = None, type_: str = "elec") -> Lecture | LectureSimple:
    """Lit la photo selon le type du compteur : « elec » (jour/nuit en kWh), « eau » ou « gaz » (m³)."""
    simple = type_ != "elec"
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low"},  # moins de réflexion : lecture moins chère (choix du 13/12/2026)
        system=SYSTEM_CALO if type_ == "calo" else SYSTEM_SIMPLE.format(quoi=QUOI.get(type_, "")) if simple else SYSTEM,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": _prepare(image_bytes)},
                    },
                    {"type": "text", "text": "Lis l'index de ce compteur." if simple
                     else "Lis les index jour et nuit de ce compteur."},
                ],
            }
        ],
        output_format=LectureSimple if simple else Lecture,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        if simple:
            return LectureSimple(numero_compteur=None, index=None, confiance="basse", remarque="Lecture impossible.")
        return Lecture(
            numero_compteur=None, index_jour=None, index_nuit=None, confiance="basse", remarque="Lecture impossible."
        )
    return response.parsed_output
