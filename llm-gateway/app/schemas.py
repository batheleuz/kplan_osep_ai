from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.messages import Backend


class TaskRequest(BaseModel):
    """Requête publique : la tâche déclarée (une entrée de l'annuaire, `service` ou `service.opération`) choisit le
    service ; `payload` est transmis tel quel au service, qui le valide (format décrit par l'API du service)."""

    task: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    payload: dict[str, Any] = Field(default_factory=dict)
    # Verrou 2 pour le chat RAG : l'application cliente déclare que l'utilisateur est autorisé à envoyer
    # des extraits documentaires à l'API externe. Sans effet pour les autres tâches.
    external_authorized: bool = False
    # Utilisateur pour qui la demande est faite (chat RAG : propriétaire de la conversation). Obligatoire pour les
    # tâches au format `task_reply` (chat). Cru sur parole en attendant l'authentification des clients.
    user_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] | None = None


class TaskResult(BaseModel):
    """Résultat d'une tâche. HTTP 200 si `succeeded`, 502 si `failed`,
    202 si `pending` (à consulter plus tard avec GET /v1/tasks/{job_id})."""

    job_id: str
    task: str
    status: Literal["pending", "succeeded", "failed"]
    # Chat RAG : génération réellement utilisée, connue à la réponse (None pour l'indexation, tant que la demande
    # est en cours, ou si aucune génération n'a eu lieu)
    backend: Backend | None = None
    model: str | None = None
    fallback_used: bool = False  # l'externe a échoué, le service a répondu avec le local
    # Service au format `http` (rapports) : code HTTP qu'il a renvoyé (ex. 404 objet introuvable, 503 base injoignable)
    service_status: int | None = None
    result: Any = None
    error: str | None = None
