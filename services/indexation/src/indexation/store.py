"""Index des documents dans Qdrant : écriture des extraits (pipeline d'indexation) et recherche (API `/v1/search`).

Le service d'indexation est le **seul** à accéder à la collection : le format des points (charge utile ci-dessous)
lui est propre. Les autres services cherchent dans l'index par son API (`POST /v1/search`).
"""

import uuid
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from indexation.chunking import Chunk
from indexation.documents import Document
from indexation.errors import HandlerError, TransientError
from indexation.messages import Passage

# Espace de noms des identifiants de points : un passage donné a toujours le même identifiant
_POINT_NAMESPACE = uuid.UUID("6f1d2c4e-8a3b-4c5d-9e7f-0a1b2c3d4e5f")


def point_id(document_id: str, chunk_index: int) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{document_id}:{chunk_index}"))


async def qdrant_call(call: Awaitable[Any]) -> Any:
    """Erreurs de Qdrant : passagères si le serveur est injoignable ou en erreur 5xx, définitives sinon."""
    try:
        return await call
    except ResponseHandlingException as e:
        raise TransientError("Qdrant injoignable.") from e
    except UnexpectedResponse as e:
        if e.status_code is not None and e.status_code >= 500:
            raise TransientError(f"Qdrant indisponible ({e.status_code}).") from e
        raise HandlerError(f"Erreur de Qdrant ({e.status_code}).") from e


class DocumentStore:
    def __init__(self, client: AsyncQdrantClient, collection: str) -> None:
        self.client = client
        self.collection = collection

    async def exists(self) -> bool:
        return await self.client.collection_exists(self.collection)

    async def ensure_collection(self, dimension: int, model: str) -> None:
        """Crée la collection si besoin, sinon vérifie qu'elle correspond au modèle configuré."""
        if not await self.exists():
            await self.client.create_collection(
                self.collection,
                vectors_config=models.VectorParams(size=dimension, distance=models.Distance.COSINE),
            )
            # Champs filtrés par la recherche et le remplacement d'un document
            for field in ("document_id", "related_to_object_type", "related_to_object_id", "embedding_model"):
                await self.client.create_payload_index(
                    self.collection, field_name=field, field_schema=models.PayloadSchemaType.KEYWORD
                )
            return
        await self.check_model(dimension, model)

    async def check_model(self, dimension: int, model: str) -> None:
        """Refuse de mélanger des vecteurs de modèles différents : ils ne sont pas comparables, même à dimension égale
        (ex. bge-m3 et multilingual-e5-large font tous deux 1024). Une question encodée avec un autre modèle que les
        documents donnerait des résultats faux sans erreur."""
        info = await self.client.get_collection(self.collection)
        size = info.config.params.vectors.size
        if size != dimension:
            raise HandlerError(
                f"La collection « {self.collection} » attend des vecteurs de dimension {size}, le modèle configuré en "
                f"produit {dimension} : réindexation complète nécessaire."
            )
        points, _ = await self.client.scroll(self.collection, limit=1, with_payload=["embedding_model"])
        if points and points[0].payload.get("embedding_model") != model:
            raise HandlerError(
                f"La collection « {self.collection} » a été indexée avec le modèle "
                f"« {points[0].payload.get('embedding_model')} », pas « {model} » : réindexation complète nécessaire."
            )

    async def replace_document(
        self,
        document: Document,
        kind: str,
        chunks: list[Chunk],
        vectors: list[list[float]],
        model: str,
    ) -> None:
        """Remplace tous les extraits d'un document (réindexer un document ne laisse aucun extrait obsolète)."""
        await self.client.delete(
            self.collection,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[models.FieldCondition(key="document_id", match=models.MatchValue(value=document.document_id))]
                )
            ),
            wait=True,
        )
        indexed_at = datetime.now(UTC).isoformat()
        points = [
            models.PointStruct(
                id=point_id(document.document_id, chunk.index),
                vector=vector,
                payload={
                    "document_id": document.document_id,
                    "related_to_object_type": document.related_to_object_type,
                    "related_to_object_id": document.related_to_object_id,
                    "title": document.name,
                    "format": kind,
                    "chunk_index": chunk.index,
                    "page_start": chunk.page_start,
                    "page_end": chunk.page_end,
                    "text": chunk.text,  # sans le titre (ajouté seulement pour l'embedding)
                    "embedding_model": model,
                    "indexed_at": indexed_at,
                },
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        await self.client.upsert(self.collection, points=points, wait=True)

    async def search(
        self, vector: list[float], model: str, scope: str, scope_id: str, top_k: int, score_threshold: float | None
    ) -> list[Passage]:
        """Extraits les plus proches du vecteur, parmi les documents rattachés à l'entité (projet ou programme)."""
        conditions = [
            models.FieldCondition(key="embedding_model", match=models.MatchValue(value=model)),
            models.FieldCondition(key="related_to_object_type", match=models.MatchValue(value=scope)),
            models.FieldCondition(key="related_to_object_id", match=models.MatchValue(value=scope_id)),
        ]
        response = await self.client.query_points(
            self.collection,
            query=vector,
            query_filter=models.Filter(must=conditions),
            limit=top_k,
            score_threshold=score_threshold,
            with_payload=True,
        )
        return [
            Passage(
                document_id=p.payload["document_id"],
                chunk_index=p.payload["chunk_index"],
                score=p.score,
                text=p.payload["text"],
                title=p.payload.get("title"),
                page_start=p.payload.get("page_start"),
                page_end=p.payload.get("page_end"),
            )
            for p in response.points
        ]
