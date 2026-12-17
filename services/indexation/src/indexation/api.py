"""API HTTP du service d'indexation (documentation interactive : `/docs`), et consommateur de la file RabbitMQ de la
passerelle, lancé en tâche de fond dans le même processus.

Le service est le seul propriétaire de l'index des documents (collection Qdrant) et du modèle d'embeddings.

- `POST /v1/indexation` : corps `IndexationRequest` (`{"id": …}`) ; lit le document dans la base OSEP, l'indexe et
  renvoie le résultat (HTTP 200). Même traitement qu'une demande reçue par la file, mais synchrone et sans nouvel
  essai différé.
- `POST /v1/search` : corps `SearchRequest`, réponse `SearchResult` (liste vide si rien n'est indexé dans le
  périmètre). Appelée par le chat RAG.
- `GET /health` : sans authentification ; état de la connexion à RabbitMQ.

Jeton `Authorization: Bearer <SERVER__API_KEY>`, désactivé si `SERVER__API_KEY` est vide (dev). Erreurs : 401 sans
jeton valide ; 422 corps non conforme (seulement les champs en erreur, jamais les valeurs) ou document inexploitable
(introuvable ou supprimé en base, sans fichier, rattachement non pris en charge, format, fichier absent du
stockage…) ; 503 échec passager (base OSEP, modèle d'embeddings, stockage ou Qdrant injoignable, délai dépassé) ;
500 échec définitif de la recherche (ex. index d'un autre modèle) ou erreur interne. Jamais de contenu (texte, nom
du document, question) dans les logs ni dans les messages d'erreur.
"""

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from qdrant_client import AsyncQdrantClient

from indexation.config import Settings
from indexation.documents import DocumentRepository
from indexation.embeddings import embed
from indexation.errors import HandlerError, TransientError
from indexation.extraction import missing_tools
from indexation.handler import IndexationService
from indexation.messages import IndexationRequest, Passage, SearchRequest, SearchResult
from indexation.sovereignty import assert_local_endpoint
from indexation.storage import create_storage
from indexation.store import DocumentStore, qdrant_call
from indexation.worker import QueueWorker, RetryPolicy

logger = logging.getLogger("indexation.api")


def create_app(settings: Settings) -> FastAPI:
    # Jeton vide : authentification désactivée (dev seulement)
    api_key = settings.server.api_key.get_secret_value().encode() if settings.server.api_key else None
    bearer = HTTPBearer(auto_error=False)
    embeddings = settings.embeddings

    def authenticated(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:  # noqa: B008
        if api_key is None:
            return
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), api_key):
            raise HTTPException(401, "Jeton absent ou invalide.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if api_key is None:
            logger.warning("SERVER__API_KEY vide : authentification de l'API désactivée (dev seulement)")
        # Les textes et les questions ne partent que vers un serveur d'embeddings local (démarrage refusé sinon)
        assert_local_endpoint(embeddings.base_url)
        if missing := missing_tools():
            logger.warning(
                "Outils absents (%s) : les PDF et les images ne pourront pas être indexés", ", ".join(missing)
            )
        q = settings.qdrant
        qdrant = AsyncQdrantClient(
            url=q.url, api_key=q.api_key.get_secret_value() if q.api_key else None, timeout=q.timeout_s
        )
        # Base OSEP en lecture seule (table `document`) : démarrage refusé si l'adresse n'est pas privée
        documents = DocumentRepository(settings.osep_db, settings.object_types)
        await documents.open()
        # Pas de redirection suivie : un serveur d'embeddings ne peut pas renvoyer les textes ailleurs
        async with httpx.AsyncClient(follow_redirects=False) as http:
            store = DocumentStore(qdrant, q.collection)
            service = IndexationService(settings, documents, create_storage(settings.storage), http, store)
            app.state.store, app.state.http, app.state.service = store, http, service
            app.state.worker, stop, worker_task = None, asyncio.Event(), None
            if settings.rabbitmq.enabled:
                app.state.worker = QueueWorker(
                    service.handle, settings.rabbitmq, handler_timeout_s=settings.handler_timeout_s,
                    retry=RetryPolicy(settings.retry.delay_s, settings.retry.max_attempts),
                )
                worker_task = asyncio.create_task(app.state.worker.run(stop))
            logger.info(
                "Service d'indexation prêt : http://%s:%d (collection %s, embeddings %s, file %s)",
                settings.server.host, settings.server.port, q.collection, embeddings.model,
                settings.rabbitmq.queue if settings.rabbitmq.enabled else "désactivée",
            )
            try:
                yield
            finally:
                stop.set()  # plus de nouveaux messages ; les traitements en cours vont à leur terme
                if worker_task is not None:
                    await asyncio.gather(worker_task, return_exceptions=True)
                await qdrant.close()
                await documents.close()
        logger.info("Service d'indexation arrêté")

    app = FastAPI(title="Service d'indexation", version="0.2.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:  # noqa: ARG001
        # Le détail par défaut de FastAPI recopie les valeurs reçues : seulement les champs
        champs = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        detail = f"Demande non conforme (champs : {', '.join(champs)})."
        return JSONResponse(status_code=422, content={"detail": detail})

    async def run(call: Awaitable[Any], timeout_s: float, what: str, definitive_status: int) -> Any:
        """Exécute un traitement borné et traduit ses échecs en codes HTTP (messages sans contenu)."""
        try:
            return await asyncio.wait_for(call, timeout=timeout_s)
        except TransientError as e:
            logger.warning("%s impossible (passager) : %s", what, e)
            raise HTTPException(503, str(e)) from e
        except HandlerError as e:
            logger.warning("%s impossible : %s", what, e)
            raise HTTPException(definitive_status, str(e)) from e
        except TimeoutError as e:
            logger.warning("%s : délai de %s s dépassé", what, timeout_s)
            raise HTTPException(503, "Délai de traitement dépassé.") from e
        except Exception as e:
            # Détail en DEBUG seulement : il pourrait contenir du contenu
            logger.error("%s : erreur interne (%s)", what, type(e).__name__)
            logger.debug("Détail", exc_info=True)
            raise HTTPException(500, "Erreur interne du service.") from e

    async def find(store: DocumentStore, http: httpx.AsyncClient, body: SearchRequest) -> list[Passage]:
        if not await qdrant_call(store.exists()):
            return []  # aucun document indexé
        await qdrant_call(store.check_model(embeddings.dimension, embeddings.model))
        vector = (await embed(http, embeddings, [body.query]))[0]
        return await qdrant_call(
            store.search(vector, embeddings.model, body.scope, body.scope_id, body.top_k, body.score_threshold)
        )

    @app.get("/health")
    async def health(request: Request) -> dict:
        worker: QueueWorker | None = request.app.state.worker
        return {
            "status": "ok",
            "rabbitmq": {"enabled": worker is not None, "connected": worker is not None and worker.connected},
        }

    @app.post("/v1/indexation", dependencies=[Depends(authenticated)])
    async def index(body: IndexationRequest, request: Request) -> dict[str, Any]:
        service: IndexationService = request.app.state.service
        return await run(service.index(body.id, "HTTP"), settings.handler_timeout_s, "Indexation", 422)

    @app.post("/v1/search", dependencies=[Depends(authenticated)])
    async def search(body: SearchRequest, request: Request) -> SearchResult:
        start = time.perf_counter()
        passages = await run(
            find(request.app.state.store, request.app.state.http, body), settings.search_timeout_s, "Recherche", 500
        )
        logger.info(
            "Recherche %s %s : %d extrait(s) en %d ms",
            body.scope, body.scope_id, len(passages), int((time.perf_counter() - start) * 1000),
        )
        return SearchResult(passages=passages, embedding_model=embeddings.model)

    return app
