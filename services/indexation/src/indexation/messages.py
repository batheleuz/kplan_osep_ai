"""API du service d'indexation : formats de référence, que ses clients (passerelle, chat RAG) reprennent.

- HTTP (`api.py`) : `POST /v1/indexation` (corps `IndexationRequest`) et `POST /v1/search` (`SearchRequest` →
  `SearchResult`), décrits par l'OpenAPI du service (`/docs`) ;
- RabbitMQ (`worker.py`) : `TaskMessage` lu dans `llm_gateway.tasks.indexation` (`payload` : `IndexationRequest`),
  `TaskReply` publié dans `reply_to` avec le même `correlation_id`.

Champs inconnus ignorés (compatibilité ascendante). Un changement incompatible du format RabbitMQ incrémente
`SCHEMA_VERSION`, en même temps que la passerelle ; un changement incompatible de l'API HTTP change sa version (`/v2`).
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

SCHEMA_VERSION = 7
TASK = "indexation"  # nom de la tâche : clé de routage et suffixe des noms de files de la passerelle


def _minuscules(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


def _entier_accepte(value: Any) -> Any:
    """Identifiant numérique de l'application : un entier est accepté et converti en chaîne."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


# Identifiant d'une entité de l'application (projet, programme) : chaîne, ou entier converti
Identifier = Annotated[
    str, BeforeValidator(_entier_accepte), StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
# Périmètre d'une recherche : documents rattachés à un projet ou à un programme (casse indifférente)
ObjectType = Annotated[Literal["project", "program"], BeforeValidator(_minuscules)]


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class IndexationRequest(_Message):
    """Demande d'indexation : l'identifiant du document dans l'application. Le service lit le reste (nom, chemin,
    rattachement) dans la table `document` de la base OSEP (`indexation.documents`)."""

    id: Annotated[int, Field(gt=0)]


class TaskMessage(_Message):
    """Demande reçue par la file RabbitMQ (publiée par la passerelle)."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str
    created_at: datetime
    reply_to: str  # file où publier le `TaskReply`
    payload: dict[str, Any] = Field(default_factory=dict)  # `IndexationRequest`


class TaskReply(_Message):
    """Réponse publiée dans `reply_to`."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str = TASK
    status: Literal["succeeded", "failed"]
    result: Any = None
    error: str | None = None


class SearchRequest(_Message):
    """Recherche dans l'index. La question est encodée ici, avec le modèle d'embeddings de l'index."""

    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    scope: ObjectType  # documents rattachés à ce projet, ou à ce programme
    scope_id: Identifier
    top_k: int = Field(default=4, ge=1, le=50)
    score_threshold: float | None = None  # score cosinus minimal (aucun seuil par défaut)


class Passage(_Message):
    """Extrait d'un document trouvé par la recherche."""

    document_id: str
    chunk_index: int
    score: float
    text: str
    title: str | None = None  # nom du document
    page_start: int | None = None  # pages couvertes (None : format sans pages)
    page_end: int | None = None


class SearchResult(_Message):
    """Extraits du plus pertinent au moins pertinent (liste vide si rien n'est indexé dans ce périmètre)."""

    passages: list[Passage]
    embedding_model: str  # modèle de l'index, avec lequel la question a été encodée
