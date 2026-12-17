"""Point d'entrée du service d'indexation : `uv run indexation` (ou `python -m indexation`).

Un seul processus : l'API HTTP (`api.py`) et, en tâche de fond, le consommateur de la file de la passerelle.
"""

import logging

import uvicorn

from indexation.api import create_app
from indexation.config import Settings


def main() -> None:
    settings = Settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    for noisy in ("httpx", "botocore", "boto3", "s3transfer", "aio_pika", "aiormq"):  # pas une ligne par requête
        logging.getLogger(noisy).setLevel(logging.WARNING)
    uvicorn.run(
        create_app(settings),
        host=settings.server.host,
        port=settings.server.port,
        log_config=None,  # journalisation configurée ci-dessus
        access_log=False,  # aucune ligne par requête
        # Sur SIGTERM : plus de nouvelles demandes, les traitements en cours vont à leur terme (dans ce délai)
        timeout_graceful_shutdown=int(settings.handler_timeout_s),
    )


if __name__ == "__main__":
    main()
