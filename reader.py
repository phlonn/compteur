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


def read_meter(image_bytes: bytes, api_key: str | None = None) -> Lecture:
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=4000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium"},
        system=SYSTEM,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/jpeg", "data": _prepare(image_bytes)},
                    },
                    {"type": "text", "text": "Lis les index jour et nuit de ce compteur."},
                ],
            }
        ],
        output_format=Lecture,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        return Lecture(
            numero_compteur=None, index_jour=None, index_nuit=None, confiance="basse", remarque="Lecture impossible."
        )
    return response.parsed_output
