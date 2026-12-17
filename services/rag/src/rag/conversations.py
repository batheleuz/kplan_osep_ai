"""Conversations du chat RAG, dans le schéma MySQL du service (tables `chat_conversation` et `chat_message`).

Une conversation par (utilisateur, périmètre, identifiant) : `project` ou `program` et l'identifiant de l'entité.
Le contenu des messages n'apparaît jamais dans les logs. Dates en UTC (fuseau de la session fixé par
`rag.database.create_pool`).
"""

import asyncio
import json
import uuid
from typing import Any

import aiomysql

from rag.database import acquire

# Tables créées au démarrage si besoin (l'utilisateur du service a les droits CREATE, SELECT, INSERT, UPDATE,
# REFERENCES et INDEX sur le schéma du service seulement). Collation binaire : identifiants comparés à l'octet près.
SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS chat_conversation (
        id         CHAR(36)     NOT NULL PRIMARY KEY,
        user_id    VARCHAR(128) NOT NULL,
        scope      ENUM('project', 'program') NOT NULL,
        scope_id   VARCHAR(64)  NOT NULL,
        created_at DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        UNIQUE KEY chat_conversation_unique (user_id, scope, scope_id)  -- une conversation par utilisateur et entité
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin
    """,
    """
    CREATE TABLE IF NOT EXISTS chat_message (
        id              BIGINT       NOT NULL AUTO_INCREMENT PRIMARY KEY,
        conversation_id CHAR(36)     NOT NULL,
        role            ENUM('user', 'assistant') NOT NULL,
        content         MEDIUMTEXT   NOT NULL,
        sources         JSON         NULL,      -- réponses : extraits cités
        model           VARCHAR(200) NULL,      -- réponses : modèle de génération (null : aucune génération)
        created_at      DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
        KEY chat_message_conversation (conversation_id, id),
        CONSTRAINT chat_message_conversation_fk FOREIGN KEY (conversation_id)
            REFERENCES chat_conversation (id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_bin
    """,
)

_ER_LOCK_DEADLOCK = 1213  # transaction annulée par InnoDB pour sortir d'un interblocage
_DEADLOCK_ATTEMPTS = 3

_KEY = "user_id = %s AND scope = %s AND scope_id = %s"


class ConversationStore:
    """Chaque opération est bornée par `MYSQL__QUERY_TIMEOUT_S` ; une erreur remonte (« Erreur interne du service »),
    et une connexion en erreur n'est jamais remise dans le pool (transaction en cours annulée par sa fermeture)."""

    def __init__(self, pool: aiomysql.Pool, timeout_s: float) -> None:
        self.pool = pool
        self.timeout_s = timeout_s

    async def ensure_schema(self) -> None:
        async with acquire(self.pool) as conn, conn.cursor() as cursor:
            for statement in SCHEMA:
                await cursor.execute(statement)

    async def current(self, user_id: str, scope: str, scope_id: str) -> str:
        """Identifiant de la conversation de l'utilisateur sur cette entité (créée si besoin)."""
        return await asyncio.wait_for(self._current_with_retry(user_id, scope, scope_id), timeout=self.timeout_s)

    async def _current_with_retry(self, user_id: str, scope: str, scope_id: str) -> str:
        # Deux créations simultanées sur l'index unique peuvent s'interbloquer : InnoDB annule l'une des transactions,
        # qu'il suffit de rejouer.
        for _ in range(_DEADLOCK_ATTEMPTS - 1):
            try:
                return await self._current(user_id, scope, scope_id)
            except aiomysql.OperationalError as e:
                if e.args[0] != _ER_LOCK_DEADLOCK:
                    raise
        return await self._current(user_id, scope, scope_id)

    async def _current(self, user_id: str, scope: str, scope_id: str) -> str:
        key = (user_id, scope, scope_id)
        async with acquire(self.pool) as conn, conn.cursor() as cursor:
            # Création concurrente possible : l'index unique tranche (doublon ignoré), puis on relit la conversation
            await cursor.execute(
                "INSERT INTO chat_conversation (id, user_id, scope, scope_id) VALUES (%s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE id = id",
                (str(uuid.uuid4()), *key),
            )
            await cursor.execute(f"SELECT id FROM chat_conversation WHERE {_KEY}", key)
            (conversation_id,) = await cursor.fetchone()
        return conversation_id

    async def history(self, conversation_id: str, turns: int) -> list[tuple[str, str]]:
        """Derniers échanges (`turns` questions-réponses), du plus ancien au plus récent."""
        if turns == 0:
            return []
        return await asyncio.wait_for(self._history(conversation_id, turns), timeout=self.timeout_s)

    async def _history(self, conversation_id: str, turns: int) -> list[tuple[str, str]]:
        async with acquire(self.pool) as conn, conn.cursor() as cursor:
            await cursor.execute(
                "SELECT role, content FROM ("
                "  SELECT id, role, content FROM chat_message WHERE conversation_id = %s ORDER BY id DESC LIMIT %s"
                ") recent ORDER BY id",
                (conversation_id, turns * 2),
            )
            return [(role, content) for role, content in await cursor.fetchall()]

    async def append_exchange(
        self, conversation_id: str, question: str, answer: str, sources: list[dict[str, Any]], model: str | None
    ) -> None:
        """Enregistre la question et la réponse ensemble (rien n'est enregistré si la génération échoue)."""
        await asyncio.wait_for(
            self._append_exchange(conversation_id, question, answer, sources, model), timeout=self.timeout_s
        )

    async def _append_exchange(
        self, conversation_id: str, question: str, answer: str, sources: list[dict[str, Any]], model: str | None
    ) -> None:
        async with acquire(self.pool) as conn, conn.cursor() as cursor:
            await conn.begin()
            await cursor.execute(
                "INSERT INTO chat_message (conversation_id, role, content) VALUES (%s, 'user', %s)",
                (conversation_id, question),
            )
            await cursor.execute(
                "INSERT INTO chat_message (conversation_id, role, content, sources, model) "
                "VALUES (%s, 'assistant', %s, %s, %s)",
                (conversation_id, answer, json.dumps(sources, ensure_ascii=False), model),
            )
            await conn.commit()
