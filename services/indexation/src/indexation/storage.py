"""Téléchargement du fichier d'un document depuis le stockage privé (disque local ou S3/Garage, `STORAGE__DRIVER`).

Le fichier est copié dans un dossier temporaire fourni par l'appelant (supprimé après l'indexation).
"""

import asyncio
import shutil
from pathlib import Path, PurePosixPath
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from indexation.config import StorageSettings
from indexation.errors import HandlerError, TransientError


class DocumentStorage(Protocol):
    async def download(self, path: str, destination: Path) -> None:
        """Copie le fichier `path` (chemin enregistré en base) vers `destination`."""


def _relative_key(path: str) -> PurePosixPath:
    """Chemin relatif sûr : refuse les remontées (`..`) qui sortiraient du stockage."""
    key = PurePosixPath(path.lstrip("/"))
    if not key.parts or ".." in key.parts:
        raise HandlerError("Chemin du fichier invalide.")
    return key


class LocalStorage:
    def __init__(self, root: str, max_bytes: int) -> None:
        self.root = Path(root).resolve()
        self.max_bytes = max_bytes

    async def download(self, path: str, destination: Path) -> None:
        source = (self.root / _relative_key(path)).resolve()
        if not source.is_relative_to(self.root):  # lien symbolique qui sortirait du stockage
            raise HandlerError("Chemin du fichier invalide.")
        if not self.root.is_dir():
            raise TransientError("Stockage local indisponible.")
        if not source.is_file():
            raise HandlerError("Fichier introuvable dans le stockage.")
        if source.stat().st_size > self.max_bytes:
            raise HandlerError(f"Fichier trop volumineux (plus de {self.max_bytes // (1024 * 1024)} Mo).")
        await asyncio.to_thread(shutil.copyfile, source, destination)


class S3Storage:
    """S3 compatible (Garage) : adressage par chemin, signature v4. boto3 est synchrone, donc exécuté dans un thread."""

    def __init__(self, settings: StorageSettings) -> None:
        self.bucket = settings.s3_bucket
        self.prefix = PurePosixPath(settings.s3_prefix.strip("/")) if settings.s3_prefix.strip("/") else None
        self.max_bytes = settings.max_bytes
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key.get_secret_value(),
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
            config=Config(s3={"addressing_style": "path"}, signature_version="s3v4", retries={"max_attempts": 2},
                          connect_timeout=10, read_timeout=60),
        )

    def _download(self, key: str, destination: Path) -> None:
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
            if head["ContentLength"] > self.max_bytes:
                raise HandlerError(f"Fichier trop volumineux (plus de {self.max_bytes // (1024 * 1024)} Mo).")
            self.client.download_file(self.bucket, key, str(destination))
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey", "NotFound"):
                raise HandlerError("Fichier introuvable dans le stockage.") from e
            if code in ("403", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch"):
                raise HandlerError("Accès au stockage refusé (identifiants S3).") from e
            raise TransientError(f"Erreur du stockage S3 ({code or 'inconnue'}).") from e
        except BotoCoreError as e:
            raise TransientError("Stockage S3 injoignable.") from e

    async def download(self, path: str, destination: Path) -> None:
        key = _relative_key(path)
        if self.prefix is not None:
            key = self.prefix / key
        await asyncio.to_thread(self._download, str(key), destination)


def create_storage(settings: StorageSettings) -> DocumentStorage:
    if settings.driver == "s3":
        return S3Storage(settings)
    return LocalStorage(settings.local_root, settings.max_bytes)
