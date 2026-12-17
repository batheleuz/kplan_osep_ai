"""Lecture d'un document dans la base de l'application OSEP (table `document`, lecture seule : utilisateur limité à
SELECT). La demande d'indexation ne porte que l'identifiant ; le reste (nom, chemin, rattachement) vient d'ici.

Section `OSEP_DB__*` (`OsepDBSettings`), adresse privée obligatoire. Chaque lecture est bornée par `query_timeout_s` ;
une connexion qui a connu une erreur n'est jamais remise dans le pool. Base injoignable : `TransientError` (nouvel
essai plus tard pour une demande de la file, 503 en HTTP) ; document absent, supprimé, sans fichier ou rattaché à
une entité non prise en charge : `HandlerError` (échec définitif).
"""

import asyncio
import ssl
from dataclasses import dataclass

import aiomysql
import pymysql

from indexation.config import OsepDBSettings
from indexation.errors import HandlerError, TransientError
from indexation.sovereignty import assert_local_endpoint

_DOCUMENT = """
SELECT id, name, path, related_to_object_type, related_to_object_id
FROM document
WHERE id = %s AND deleted_at IS NULL
"""


@dataclass(frozen=True)
class Document:
    """Document à indexer. Identifiants en chaînes : c'est leur forme dans l'index (filtres de la recherche)."""

    document_id: str
    name: str  # nom d'origine du fichier : titre des extraits ; son extension donne le type du fichier
    path: str  # clé du fichier dans le stockage privé (disque local ou bucket S3)
    related_to_object_type: str  # "project" ou "program"
    related_to_object_id: str


def object_type(value: str, types: dict[str, str]) -> str | None:
    """Type de rattachement normalisé : casse ignorée, nom court d'une classe PHP (`App\\Entity\\Project` →
    `project`), puis table `OBJECT_TYPES`. None : type non pris en charge."""
    short = value.strip().rsplit("\\", 1)[-1].lower()
    return types.get(short)


class DocumentRepository:
    def __init__(self, settings: OsepDBSettings, object_types: dict[str, str]):
        self._settings = settings
        self._types = {k.lower(): v for k, v in object_types.items()}
        self._pool: aiomysql.Pool | None = None

    async def open(self) -> None:
        """Pool de connexions (aucune ouverte d'avance). Lève SovereigntyError si l'hôte est public."""
        s = self._settings
        assert_local_endpoint(f"mysql://{s.host}")
        self._pool = await aiomysql.create_pool(
            host=s.host, port=s.port, user=s.username, password=s.password.get_secret_value(), db=s.database,
            ssl=ssl.create_default_context() if s.tls else None, connect_timeout=s.connect_timeout_s,
            minsize=0, maxsize=s.pool_size, charset="utf8mb4", autocommit=True, pool_recycle=3600,
            cursorclass=aiomysql.DictCursor, init_command="SET time_zone = '+00:00'",
        )

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()

    async def get(self, document_id: int) -> Document:
        try:
            row = await asyncio.wait_for(self._read(document_id), self._settings.query_timeout_s)
        except TimeoutError:
            raise TransientError("Base OSEP : lecture du document trop longue.") from None
        except (pymysql.MySQLError, OSError) as e:
            # Sans le message de l'erreur : il peut citer des valeurs
            raise TransientError(f"Base OSEP injoignable ({type(e).__name__}).") from None
        if row is None:
            raise HandlerError(f"Document {document_id} introuvable (inexistant ou supprimé).")
        if not (row["path"] or "").strip():
            raise HandlerError(f"Document {document_id} sans fichier (chemin vide).")
        kind = object_type(row["related_to_object_type"], self._types)
        if kind is None:
            raise HandlerError(
                f"Document {document_id} : rattachement non pris en charge (projet ou programme seulement)."
            )
        return Document(
            document_id=str(row["id"]), name=row["name"].strip(), path=row["path"].strip(),
            related_to_object_type=kind, related_to_object_id=str(row["related_to_object_id"]),
        )

    async def _read(self, document_id: int) -> dict | None:
        if self._pool is None:
            raise pymysql.OperationalError("pool non ouvert")
        conn = await self._pool.acquire()
        try:
            async with conn.cursor() as cur:
                await cur.execute(_DOCUMENT, (document_id,))
                return await cur.fetchone()
        except BaseException:
            conn.close()  # état inconnu : jamais remise dans le pool
            raise
        finally:
            self._pool.release(conn)
