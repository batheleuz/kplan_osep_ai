"""Exécution d'une demande de chat : traitement métier borné, réponse `TaskReply` construite quel que soit le résultat.

- `HandlerError` : échec métier, son message est renvoyé tel quel (ne jamais y mettre de contenu sensible) ;
- toute autre exception : « Erreur interne du service » (détail dans les logs, en DEBUG seulement) ;
- délai dépassé : « Délai de traitement dépassé. ».
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from rag.messages import Backend, ServiceRequest, TaskReply

logger = logging.getLogger("rag.execution")


@dataclass(frozen=True, slots=True)
class HandlerResult:
    """Résultat, avec la génération réellement utilisée."""

    result: Any
    backend: Backend | None = None
    model: str | None = None
    fallback_used: bool = False  # l'externe a échoué, l'interne a répondu


class HandlerError(Exception):
    """Échec métier : son message est renvoyé tel quel à l'utilisateur."""


def invalid_fields(error: ValidationError) -> str:
    """Champs en erreur d'une validation, sans jamais les valeurs reçues (elles peuvent contenir du contenu)."""
    return ", ".join(sorted({".".join(map(str, e["loc"])) or e["type"] for e in error.errors()}))


async def execute(
    handler: Callable[[ServiceRequest], Awaitable[HandlerResult]], msg: ServiceRequest, timeout_s: float
) -> TaskReply:
    """Aucune exception ne sort d'ici."""

    def failed(error: str) -> TaskReply:
        return TaskReply(job_id=msg.job_id, status="failed", error=error)

    try:
        result = await asyncio.wait_for(handler(msg), timeout=timeout_s)
    except HandlerError as e:
        logger.warning("Échec métier job=%s : %s", msg.job_id, e)
        return failed(str(e))
    except TimeoutError:
        logger.warning("Délai de traitement dépassé job=%s", msg.job_id)
        return failed("Délai de traitement dépassé.")
    except Exception as e:
        # Le détail (qui peut contenir du contenu) reste dans les logs du service, en DEBUG
        logger.error("Erreur interne job=%s (%s)", msg.job_id, type(e).__name__)
        logger.debug("Détail de l'erreur job=%s", msg.job_id, exc_info=True)
        return failed("Erreur interne du service.")
    return TaskReply(
        job_id=msg.job_id, status="succeeded", result=result.result,
        backend=result.backend, model=result.model, fallback_used=result.fallback_used,
    )
