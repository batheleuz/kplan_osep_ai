"""Pipeline d'indexation d'un document : téléchargement, extraction, découpage, embeddings, écriture dans Qdrant.

La demande (`messages.IndexationRequest`, en HTTP ou dans le `payload` d'un message de la file) ne porte que
l'identifiant du document. Le service lit le reste dans la table `document` de la base OSEP (`documents.py`, lecture
seule) : nom (titre ; son extension donne le type MIME), clé du fichier dans le stockage, entité de rattachement
(projet ou programme). Le modèle d'embeddings est celui de la configuration (`EMBEDDINGS__*`), pas du message.
"""

import logging
import mimetypes
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from pydantic import ValidationError

from indexation.chunking import TextChunker
from indexation.config import Settings
from indexation.documents import Document, DocumentRepository
from indexation.embeddings import embed
from indexation.errors import HandlerError, invalid_fields
from indexation.extraction import TextExtractor, detect_format
from indexation.messages import IndexationRequest, TaskMessage
from indexation.storage import DocumentStorage
from indexation.store import DocumentStore, qdrant_call

logger = logging.getLogger(__name__)

# Table MIME intégrée à Python seulement (pas /etc/mime.types) : même résultat sur la machine et dans l'image.
# Type inconnu (docx, xlsx…) : None, et l'extraction se fie à l'extension du chemin.
_MIME = mimetypes.MimeTypes(filenames=())


def embedding_text(title: str, chunk: str) -> str:
    """Texte encodé : le titre du document en tête de l'extrait (il situe l'extrait, même sans contexte)."""
    return f"{title}\n\n{chunk}"


class IndexationService:
    def __init__(
        self,
        settings: Settings,
        documents: DocumentRepository,
        storage: DocumentStorage,
        http: httpx.AsyncClient,
        store: DocumentStore,
    ) -> None:
        self.settings = settings
        self.documents = documents
        self.storage = storage
        self.http = http
        self.store = store
        self.embeddings = settings.embeddings
        self.extractor = TextExtractor(settings.extraction)
        self.chunker = TextChunker(settings.chunking)

    async def handle(self, msg: TaskMessage) -> dict[str, Any]:
        """Demande reçue par la file : `payload` validé, puis `index`."""
        try:
            request = IndexationRequest.model_validate(msg.payload)
        except ValidationError as e:
            raise HandlerError(f"Demande d'indexation invalide (champs : {invalid_fields(e)}).") from e
        return await self.index(request.id, f"job {msg.job_id}")

    async def index(self, document_id: int, origin: str) -> dict[str, Any]:
        """Lit le document dans la base OSEP, puis l'indexe. Lève HandlerError (échec définitif) ou TransientError
        (nouvel essai possible). `origin` : pour les logs."""
        start = time.perf_counter()
        document = await self.documents.get(document_id)
        return await self._index(document, origin, start)

    async def _index(self, document: Document, origin: str, start: float) -> dict[str, Any]:
        kind = detect_format(_MIME.guess_type(document.name)[0], PurePosixPath(document.path).name)

        with tempfile.TemporaryDirectory(prefix="indexation-") as tmp:
            # 1. Téléchargement depuis le stockage privé, dans un dossier temporaire
            local = Path(tmp) / ("document" + PurePosixPath(document.path).suffix.lower())
            await self.storage.download(document.path, local)
            # 2. Extraction du texte (OCR des pages sans texte)
            pages = await self.extractor.extract(local, kind)
        if not pages:
            raise HandlerError("Le document ne contient aucun texte exploitable.")

        # 3. Découpage en extraits, avec les numéros de page
        chunks = self.chunker.split(pages)
        # Collection vérifiée avant de calculer les vecteurs (même modèle, même dimension)
        await qdrant_call(self.store.ensure_collection(self.embeddings.dimension, self.embeddings.model))
        # 4. Embeddings, titre du document en tête de chaque extrait
        vectors = await embed(self.http, self.embeddings, [embedding_text(document.name, c.text) for c in chunks])
        # 5. Écriture dans Qdrant (remplace les extraits précédents du document)
        await qdrant_call(self.store.replace_document(document, kind, chunks, vectors, self.embeddings.model))

        result = {
            "document_id": document.document_id,
            "related_to_object_type": document.related_to_object_type,
            "related_to_object_id": document.related_to_object_id,
            "format": kind,
            "pages": len(pages),
            "ocr_pages": sum(p.ocr for p in pages),
            "chunks": len(chunks),
            "collection": self.store.collection,
            "embedding_model": self.embeddings.model,
            "dimension": self.embeddings.dimension,
            "duration_ms": int((time.perf_counter() - start) * 1000),
        }
        # Jamais le texte ni le titre du document dans les logs : seulement des métadonnées
        logger.info("%s, document indexé : %s", origin, result)
        return result
