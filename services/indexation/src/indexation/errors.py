"""Échecs du traitement d'un document ou d'une recherche."""

from pydantic import ValidationError


class HandlerError(Exception):
    """Échec définitif : son message est renvoyé tel quel à l'appelant (ne jamais y mettre de contenu du document)."""


class TransientError(HandlerError):
    """Échec probablement passager (serveur injoignable, délai dépassé…) : un nouvel essai a des chances de réussir.
    Une demande reçue par la file est réessayée plus tard (`worker.RetryPolicy`) ; en HTTP, réponse 503."""


def invalid_fields(error: ValidationError) -> str:
    """Champs en erreur d'une validation, sans jamais les valeurs reçues (elles peuvent contenir du contenu)."""
    return ", ".join(sorted({".".join(map(str, e["loc"])) or e["type"] for e in error.errors()}))
