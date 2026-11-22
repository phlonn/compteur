"""Accès à Google Drive : photos du compteur et sauvegarde des relevés.

Les relevés sont rangés dans le dossier caché propre à l'application (« appDataFolder ») :
ils sont ainsi les mêmes sur le PC et dans la version en ligne, et ne peuvent pas être
supprimés par erreur depuis Drive. Les photos prises dans l'application sont ajoutées
au dossier du compteur ; aucune photo n'est jamais modifiée ni supprimée."""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload

import core

BASE_DIR = Path(__file__).parent
CREDENTIALS_FILE = BASE_DIR / "credentials.json"  # client OAuth "Application de bureau"
TOKEN_FILE = BASE_DIR / "token.json"  # créé automatiquement après la 1re connexion
SCOPES = [
    "https://www.googleapis.com/auth/drive",  # lire les photos et y ranger celles prises dans l'appli
    "https://www.googleapis.com/auth/drive.appdata",  # dossier caché de l'appli : relevés et réglages
]


class DriveError(RuntimeError):
    pass


def _token_secret() -> dict | None:
    """Jeton Google fourni par les secrets de la version en ligne."""
    t = core.secret("google_token")
    if not t:
        return None
    return json.loads(t) if isinstance(t, str) else dict(t)


def en_ligne() -> bool:
    """Vrai pour la version hébergée (le jeton Google vient des secrets)."""
    return _token_secret() is not None


def is_connected() -> bool:
    return en_ligne() or TOKEN_FILE.exists()


def disconnect() -> None:
    TOKEN_FILE.unlink(missing_ok=True)


def _credentials() -> Credentials:
    info = _token_secret()
    creds = None
    if info:
        creds = Credentials.from_authorized_user_info(info)
    elif TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
    if creds and not creds.has_scopes(SCOPES):
        creds = None  # ancien jeton sans l'accès au dossier caché : nouvelle autorisation
    if creds and creds.valid:
        return creds
    if creds and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:
            creds = None
    if creds and creds.valid:
        if not info:
            TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
        return creds
    if info:
        raise DriveError(
            "L'accès à Google Drive a expiré. Relancez l'application sur le PC, reconnectez Google Drive, "
            "puis recopiez le nouveau jeton dans les secrets de Streamlit (voir README)."
        )
    if not CREDENTIALS_FILE.exists():
        raise DriveError("Fichier credentials.json introuvable. Suivez l'étape « Google Drive » du README.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
    # Ouvre le navigateur pour que vous autorisiez l'accès.
    creds = flow.run_local_server(port=0, prompt="consent")
    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    return creds


def _service():
    return build("drive", "v3", credentials=_credentials(), cache_discovery=False)


def find_folder(name: str) -> str:
    """Retourne l'id du dossier Drive portant ce nom (sans tenir compte des espaces ni des majuscules)."""
    wanted = name.strip().lower()
    safe = name.strip().replace("\\", "\\\\").replace("'", "\\'")
    res = (
        _service()
        .files()
        .list(
            q=f"name contains '{safe}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false",
            fields="files(id, name, modifiedTime)",
            orderBy="modifiedTime desc",
            pageSize=50,
        )
        .execute()
    )
    files = [f for f in res.get("files", []) if f["name"].strip().lower() == wanted]
    if not files:
        raise DriveError(f"Aucun dossier nommé « {name} » trouvé dans votre Google Drive.")
    return files[0]["id"]


def list_photos(folder_id: str) -> list[dict]:
    """Liste les images du dossier avec leur date de prise de vue."""
    svc = _service()
    photos, token = [], None
    while True:
        res = (
            svc.files()
            .list(
                q=f"'{folder_id}' in parents and mimeType contains 'image/' and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, createdTime, imageMediaMetadata(time))",
                pageSize=200,
                pageToken=token,
            )
            .execute()
        )
        for f in res.get("files", []):
            f["taken_at"], f["date_fiable"] = _taken_at(f)
            photos.append(f)
        token = res.get("nextPageToken")
        if not token:
            break
    return sorted(photos, key=lambda f: f["taken_at"])


def _taken_at(f: dict) -> tuple[str, bool]:
    """(date, fiable) : date EXIF de prise de vue si disponible, sinon date d'envoi sur Drive."""
    exif = (f.get("imageMediaMetadata") or {}).get("time")  # ex. "2026:11:18 08:32:10"
    if exif:
        try:
            return datetime.strptime(exif, "%Y:%m:%d %H:%M:%S").isoformat(), True
        except ValueError:
            pass
    created = datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00"))
    # Heure belge : le serveur en ligne tourne en temps universel.
    return created.astimezone(core.FUSEAU).replace(tzinfo=None).isoformat(timespec="seconds"), False


def download(file_id: str) -> bytes:
    request = _service().files().get_media(fileId=file_id)
    buf = io.BytesIO()
    downloader = MediaIoBaseDownload(buf, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    return buf.getvalue()


def upload_photo(data: bytes, name: str, folder_id: str) -> str:
    """Ajoute une photo JPEG dans le dossier ; renvoie l'id du fichier créé."""
    media = MediaIoBaseUpload(io.BytesIO(data), mimetype="image/jpeg")
    f = _service().files().create(body={"name": name, "parents": [folder_id]}, media_body=media, fields="id").execute()
    return f["id"]


# --- dossier caché de l'application ------------------------------------------------

def _appdata_id(svc, name: str) -> str | None:
    res = svc.files().list(spaces="appDataFolder", q=f"name = '{name}' and trashed = false", fields="files(id)").execute()
    files = res.get("files", [])
    return files[0]["id"] if files else None


def read_json(name: str) -> dict | None:
    """Contenu du fichier JSON du dossier caché, ou None s'il n'existe pas encore."""
    svc = _service()
    fid = _appdata_id(svc, name)
    if not fid:
        return None
    return json.loads(svc.files().get_media(fileId=fid).execute())


def write_json(name: str, data: dict) -> None:
    svc = _service()
    media = MediaIoBaseUpload(
        io.BytesIO(json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8")), mimetype="application/json"
    )
    fid = _appdata_id(svc, name)
    if fid:
        svc.files().update(fileId=fid, media_body=media).execute()
    else:
        svc.files().create(body={"name": name, "parents": ["appDataFolder"]}, media_body=media, fields="id").execute()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
