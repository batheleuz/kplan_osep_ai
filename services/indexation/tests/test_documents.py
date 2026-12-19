"""Lecture d'un document dans la base OSEP (`indexation.documents`).

Les tests sur un vrai MySQL créent puis suppriment un schéma de test ; ils ne tournent que si
`INDEXATION_TEST_MYSQL_PASSWORD` est défini (utilisateur qui peut créer un schéma, `root` du MySQL de dev) :

    INDEXATION_TEST_MYSQL_PASSWORD=… uv run --package indexation pytest services/indexation
"""

import asyncio
import os

import pymysql
import pytest
from indexation.config import OsepDBSettings
from indexation.documents import Document, DocumentRepository, object_type
from indexation.errors import HandlerError, TransientError
from indexation.messages import IndexationRequest
from pydantic import ValidationError

TYPES = {"project": "project", "program": "program"}
PASSWORD = os.environ.get("INDEXATION_TEST_MYSQL_PASSWORD")
HOST = os.environ.get("INDEXATION_TEST_MYSQL_HOST", "127.0.0.1")
USER = os.environ.get("INDEXATION_TEST_MYSQL_USER", "root")
DATABASE = "indexation_test"
mysql = pytest.mark.skipif(not PASSWORD, reason="INDEXATION_TEST_MYSQL_PASSWORD non défini")

TABLE = """
CREATE TABLE document (
  id int NOT NULL AUTO_INCREMENT PRIMARY KEY,
  related_to_object_id int NOT NULL,
  related_to_object_type varchar(35) NOT NULL,
  name varchar(150) NOT NULL,
  path varchar(200),
  created_by int NOT NULL,
  created_at datetime NOT NULL,
  updated_at datetime NOT NULL,
  deleted_at datetime,
  size int,
  KEY (related_to_object_id),
  KEY (related_to_object_type)
)
"""
ROWS = [
    (1, 91, "project", "Rapport annuel.pdf", "ds/2026/abc123.pdf", None),
    (2, 3, "App\\Entity\\Program", "Note.docx", " ds/note.docx ", None),
    (3, 91, "project", "Supprimé.pdf", "ds/x.pdf", "2026-01-01 00:00:00"),
    (4, 91, "project", "Sans fichier.pdf", None, None),
    (5, 7, "activity", "Activité.pdf", "ds/a.pdf", None),
]


def test_type_de_rattachement():
    assert object_type("project", TYPES) == "project"
    assert object_type(" Program ", TYPES) == "program"
    assert object_type("App\\Entity\\Project", TYPES) == "project"
    assert object_type("activity", TYPES) is None
    assert object_type("projet", {"projet": "project"}) == "project"


def test_demande():
    assert IndexationRequest.model_validate({"id": "12", "name": "ignoré"}).id == 12
    for invalid in ({}, {"id": 0}, {"id": "abc"}):
        with pytest.raises(ValidationError):
            IndexationRequest.model_validate(invalid)


@pytest.fixture(scope="module")
def database():
    conn = pymysql.connect(host=HOST, user=USER, password=PASSWORD, autocommit=True, charset="utf8mb4")
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
        cur.execute(f"CREATE DATABASE {DATABASE} CHARACTER SET utf8mb4")
        cur.execute(f"USE {DATABASE}")
        cur.execute(TABLE)
        cur.executemany(
            "INSERT INTO document (id, related_to_object_id, related_to_object_type, name, path, created_by,"
            " created_at, updated_at, deleted_at) VALUES (%s, %s, %s, %s, %s, 1, NOW(), NOW(), %s)",
            ROWS,
        )
    yield
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE {DATABASE}")
    conn.close()


def get(document_id: int, **settings) -> Document:
    async def run():
        config = OsepDBSettings(host=HOST, username=USER, password=PASSWORD or "", database=DATABASE, **settings)
        repo = DocumentRepository(config, TYPES)
        await repo.open()
        try:
            return await repo.get(document_id)
        finally:
            await repo.close()

    return asyncio.run(run())


@mysql
@pytest.mark.usefixtures("database")
def test_document():
    assert get(1) == Document("1", "Rapport annuel.pdf", "ds/2026/abc123.pdf", "project", "91")
    assert get(2) == Document("2", "Note.docx", "ds/note.docx", "program", "3")


@mysql
@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(("document_id", "message"), [
    (3, "introuvable"), (999, "introuvable"), (4, "sans fichier"), (5, "non pris en charge"),
])
def test_refus_definitifs(document_id, message):
    with pytest.raises(HandlerError, match=message) as error:
        get(document_id)
    assert not isinstance(error.value, TransientError)


@mysql
def test_base_injoignable_echec_passager():
    with pytest.raises(TransientError):
        get(1, port=1, connect_timeout_s=1)


def test_prefixe_s3(tmp_path):
    """La clé S3 = préfixe configuré + `path` enregistré en base (l'application range ses fichiers sous private/)."""
    import asyncio

    from indexation.config import StorageSettings
    from indexation.storage import S3Storage

    settings = StorageSettings(
        driver="s3", s3_endpoint="http://localhost:3900", s3_bucket="osep", s3_access_key="a", s3_secret_key="s",
        s3_prefix="private/",
    )
    storage = S3Storage(settings)
    keys = []
    storage._download = lambda key, _destination: keys.append(key)
    asyncio.run(storage.download("/documents/project/PRJ-7-1/note.docx", tmp_path / "f"))
    assert keys == ["private/documents/project/PRJ-7-1/note.docx"]
    with pytest.raises(ValueError, match="S3_PREFIX"):
        StorageSettings(driver="s3", s3_endpoint="x", s3_bucket="b", s3_access_key="a", s3_secret_key="s",
                        s3_prefix="../autre")
