"""Journal d'audit structuré : une ligne JSON par événement, sur la sortie standard.

Règle absolue : **jamais de contenu** (ni `payload` de l'utilisateur, ni `result` du service). Seules des
métadonnées sont journalisées : tâche, job, décision sur l'externe et sa raison, modèle réellement utilisé, statut,
durées.

Événements :
- `tache.routee`              : décision de routage (transport, destination, externe permis et raison), avant l'envoi ;
- `tache.terminee`            : réponse du service reçue (statut, moteur et modèle utilisés, repli, durée) ;
- `tache.en_attente`          : délai d'attente dépassé, 202 renvoyé avec le `job_id` ;
- `tache.publication_echouee` : publication non confirmée par RabbitMQ (503), après `tache.routee` ;
- `reponse.ignoree`           : réponse d'un job inconnu ou expiré (ex. après un redémarrage) ;
- `rabbitmq.injoignable`      : connexion à RabbitMQ impossible ;
- `service.injoignable`       : service RAG injoignable (503) ;
"""

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

AUDIT_LOGGER = logging.getLogger("llm_gateway.audit")

# Longueur maximale d'un message d'erreur journalisé (les erreurs viennent des services)
MAX_ERROR_LEN = 300


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "niveau": record.levelname,
            "evenement": record.getMessage(),
            **getattr(record, "audit", {}),
        }
        return json.dumps(data, ensure_ascii=False, default=str)


def setup_audit_logging(level: str = "INFO") -> None:
    """Configure le journal d'audit (idempotent)."""
    if not any(isinstance(h.formatter, JsonFormatter) for h in AUDIT_LOGGER.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        AUDIT_LOGGER.addHandler(handler)
    AUDIT_LOGGER.setLevel(level.upper())
    AUDIT_LOGGER.propagate = False


def audit(event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Journalise un événement. Ne jamais passer de contenu (payload, result) dans `fields`."""
    if isinstance(fields.get("erreur"), str):
        fields["erreur"] = fields["erreur"][:MAX_ERROR_LEN]
    AUDIT_LOGGER.log(level, event, extra={"audit": fields})
