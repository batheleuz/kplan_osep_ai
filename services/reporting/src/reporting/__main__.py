"""Point d'entrée du service de rapports : `uv run reporting` (ou `python -m reporting`)."""

import logging

import uvicorn

from reporting.api import create_app
from reporting.config import Settings


def main() -> None:
    settings = Settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    for noisy in ("httpx", "openai"):  # pas une ligne par requête HTTP
        logging.getLogger(noisy).setLevel(logging.WARNING)
    uvicorn.run(
        create_app(settings),
        host=settings.server.host,
        port=settings.server.port,
        log_config=None,  # journalisation configurée ci-dessus
        access_log=False,  # aucune ligne par requête
        # Sur SIGTERM : plus de nouvelles requêtes, les rédactions en cours vont à leur terme (dans ce délai)
        timeout_graceful_shutdown=int(settings.total_timeout_s),
    )


if __name__ == "__main__":
    main()
