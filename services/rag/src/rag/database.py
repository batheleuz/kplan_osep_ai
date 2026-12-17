"""Accès à la base du service : un schéma MySQL qui lui est propre (`rag`), conversations du chat (tables
`chat_conversation` et `chat_message`, `rag.conversations`). Aucun autre service n'y accède.

Section `MYSQL__*` (`MySQLSettings`), utilisateur dédié avec des droits limités à ce schéma.
Le pool s'ouvre avec `create_pool()`, qui refuse une adresse publique (la base contient des données internes). Une
connexion prise avec `acquire()` n'est jamais remise dans le pool après une erreur (délai, coupure, annulation) :
son état est inconnu. Toujours borner une opération par `asyncio.wait_for(…, settings.query_timeout_s)`, car une
connexion coupée par le réseau sans fermeture attendrait sinon indéfiniment.
"""

import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiomysql
from pydantic import BaseModel, Field, SecretStr

from rag.sovereignty import assert_local_endpoint


class MySQLSettings(BaseModel):
    """Section `MYSQL__*` (paramètres séparés : pas d'URL à encoder)."""

    host: str = "localhost"  # adresse privée obligatoire
    port: int = 3306
    username: str = "rag"
    password: SecretStr = SecretStr("")  # jamais affiché ni journalisé
    database: str = "rag"  # schéma du service
    tls: bool = False  # true en prod si la base est sur une autre machine (certificat et nom d'hôte vérifiés)
    connect_timeout_s: float = 5.0
    query_timeout_s: float = 10.0  # durée maximale d'une opération (connexion comprise)
    pool_size: int = Field(default=5, ge=1)


async def create_pool(settings: MySQLSettings) -> aiomysql.Pool:
    """Pool de connexions (aucune ouverte d'avance), en UTC et utf8mb4. Lève SovereigntyError si l'hôte est public."""
    assert_local_endpoint(f"mysql://{settings.host}")
    return await aiomysql.create_pool(
        host=settings.host, port=settings.port, user=settings.username,
        password=settings.password.get_secret_value(), db=settings.database,
        ssl=ssl.create_default_context() if settings.tls else None, connect_timeout=settings.connect_timeout_s,
        minsize=0, maxsize=settings.pool_size, charset="utf8mb4", autocommit=True, pool_recycle=3600,
        init_command="SET time_zone = '+00:00'",
    )


@asynccontextmanager
async def acquire(pool: aiomysql.Pool) -> AsyncIterator[aiomysql.Connection]:
    """Connexion du pool, fermée (et donc jamais réutilisée) si une exception sort du bloc."""
    conn = await pool.acquire()
    try:
        yield conn
    except BaseException:
        conn.close()
        raise
    finally:
        pool.release(conn)
