"""Formats d'échange avec les services, dont la passerelle est cliente. La référence est dans chaque service, qui
publie son API (OpenAPI `/docs`) :
- transport RabbitMQ (indexation) : `services/indexation/src/indexation/messages.py` (`TaskMessage`, `TaskReply`) ;
- HTTP au format `task_reply` (chat RAG, `POST /v1/chat`) : `services/rag/src/rag/messages.py` (`ServiceRequest`,
  `TaskReply`).
Les services HTTP au format `http` (rapports) reçoivent le payload tel quel : aucun format ici.

La passerelle ne valide pas les `payload` : elle les transmet tels quels, et le service répond `failed` (avec les
champs en erreur) s'ils ne sont pas conformes. Une réponse qui ne respecte pas `TaskReply` rend le job `failed`.
`SCHEMA_VERSION` doit être celle des services.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

SCHEMA_VERSION = 7


class Backend(StrEnum):
    """Moteur de génération réellement utilisé par le chat RAG."""

    LOCAL = "local"
    EXTERNAL = "externe"


class _Message(BaseModel):
    # Champs inconnus ignorés : un service plus récent peut enrichir sa réponse
    model_config = ConfigDict(extra="ignore", frozen=True)


class TaskMessage(_Message):
    """Demande publiée dans la file de requêtes d'un service (RabbitMQ : l'indexation)."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str  # nom de la tâche (annuaire) : clé de routage RabbitMQ et suffixe des noms de files
    created_at: datetime
    reply_to: str  # file où le service publie son `TaskReply`
    payload: dict[str, Any] = Field(default_factory=dict)


class ServiceRequest(_Message):
    """Corps envoyé aux services HTTP au format `task_reply` (chat RAG : `POST /v1/chat`)."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str
    created_at: datetime
    user_id: str  # utilisateur pour qui la passerelle agit (propriétaire de la conversation)
    external_allowed: bool = False  # vrai seulement si les deux verrous de la passerelle sont ouverts
    payload: dict[str, Any] = Field(default_factory=dict)


class TaskReply(_Message):
    """Réponse d'un service : dans sa file de réponse (avec `correlation_id` = `job_id`), ou en HTTP."""

    schema_version: Literal[7] = SCHEMA_VERSION
    job_id: str
    task: str
    status: Literal["succeeded", "failed"]
    result: Any = None
    error: str | None = None
    # Chat RAG : génération réellement utilisée (None pour l'indexation, ou sans génération)
    backend: Backend | None = None
    model: str | None = None
    fallback_used: bool = False


def invalid_fields(error: ValidationError) -> str:
    """Champs en erreur d'une validation, sans jamais les valeurs reçues (elles peuvent contenir du contenu)."""
    return ", ".join(sorted({".".join(map(str, e["loc"])) or e["type"] for e in error.errors()}))
