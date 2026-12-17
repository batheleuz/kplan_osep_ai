"""Formats de l'API du chat RAG (`POST /v1/chat`, décrite par l'OpenAPI du service : `/docs`), et ceux de l'API de
recherche du service d'indexation, dont ce service est client (référence : `indexation/messages.py`).

Champs inconnus ignorés (compatibilité ascendante). Un changement incompatible change la version de l'API (`/v2`).
"""

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SCHEMA_VERSION = 7
TASK = "chat"


class Backend(StrEnum):
    """Moteur de génération réellement utilisé."""

    LOCAL = "local"
    EXTERNAL = "externe"


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class ServiceRequest(_Message):
    """Corps de `POST /v1/chat`. La passerelle remplit l'enveloppe (`job_id`, `created_at`, `external_allowed`) ;
    pour un test direct, seuls `user_id` et `payload` sont nécessaires."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    task: Literal["chat"] = TASK
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    # Utilisateur pour qui la demande est faite (propriétaire de la conversation)
    user_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    # Le service PEUT utiliser son LLM externe (repli sur l'interne s'il échoue) ; sinon il reste sur l'interne.
    # La passerelle le met à vrai seulement si ses deux verrous sont ouverts.
    external_allowed: bool = False
    payload: dict[str, Any] = Field(default_factory=dict)  # `service.ChatRequest`


class TaskReply(_Message):
    """Réponse de `POST /v1/chat` (HTTP 200, que la demande ait réussi ou échoué)."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str = TASK
    status: Literal["succeeded", "failed"]
    result: Any = None
    error: str | None = None
    backend: Backend | None = None  # génération réellement utilisée (None : aucune génération)
    model: str | None = None
    fallback_used: bool = False  # l'externe a échoué, le service a répondu avec l'interne


# --- Client de la recherche du service d'indexation ---


class SearchRequest(_Message):
    query: str
    scope: Literal["project", "program"]
    scope_id: str
    top_k: int
    score_threshold: float | None = None


class Passage(_Message):
    document_id: str
    chunk_index: int
    score: float
    text: str
    title: str | None = None  # nom du document
    page_start: int | None = None  # pages couvertes (None : format sans pages)
    page_end: int | None = None


class SearchResult(_Message):
    passages: list[Passage]
    embedding_model: str  # modèle de l'index
