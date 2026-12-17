"""API HTTP du chat RAG (documentation interactive : `/docs`), appelée par la passerelle, ou directement pour tester
le service seul.

- `POST /v1/chat` : corps `ServiceRequest` (`messages.py` ; pour un test direct, `user_id` et `payload` suffisent),
  réponse `TaskReply` en HTTP 200, que la demande ait réussi (`succeeded`) ou échoué (`failed`, avec le message de
  `HandlerError`). 401 sans jeton valide (`Authorization: Bearer <SERVER__API_KEY>` ; aucun contrôle si
  `SERVER__API_KEY` est vide, en dev), 422 si le corps n'est pas
  conforme (seulement les champs en erreur, jamais les valeurs reçues).
- `GET /health` : sans authentification, pour le healthcheck du conteneur.
"""

import logging
import secrets
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from rag.config import Settings
from rag.conversations import ConversationStore
from rag.database import create_pool
from rag.execution import execute
from rag.messages import ServiceRequest, TaskReply
from rag.retrieval import SearchClient
from rag.service import RagService
from rag.sovereignty import assert_local_endpoint

logger = logging.getLogger(__name__)


def create_app(settings: Settings) -> FastAPI:
    # Jeton vide : authentification désactivée (dev seulement)
    api_key = settings.server.api_key.get_secret_value().encode() if settings.server.api_key else None
    bearer = HTTPBearer(auto_error=False)

    def authenticated(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:  # noqa: B008
        if api_key is None:
            return
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), api_key):
            raise HTTPException(401, "Jeton absent ou invalide.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if api_key is None:
            logger.warning("SERVER__API_KEY vide : authentification de l'API désactivée (dev seulement)")
        # Le LLM interne et la recherche (qui reçoit les questions) doivent être sur une adresse privée (démarrage
        # refusé sinon)
        assert_local_endpoint(settings.local_llm.base_url)
        assert_local_endpoint(settings.search.url)
        pool = await create_pool(settings.mysql)  # adresse privée obligatoire, comme les modèles
        conversations = ConversationStore(pool, settings.mysql.query_timeout_s)
        await conversations.ensure_schema()  # démarrage refusé si la base est injoignable
        s = settings.search
        # Pas de redirection suivie : la recherche ne peut pas renvoyer la question ailleurs
        search_http = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(s.timeout_s, connect=s.connect_timeout_s),
            headers={"Authorization": f"Bearer {s.api_key.get_secret_value()}"} if s.api_key else {},
        )
        async with search_http:
            app.state.service = RagService(settings, SearchClient(search_http, s.url), conversations)
            external = settings.external_llm
            logger.info(
                "Service « chat » prêt : http://%s:%d/v1/chat (interne %s, externe %s, recherche %s)",
                settings.server.host, settings.server.port, settings.local_llm.model,
                external.model if external.configured else "non configuré", s.url,
            )
            try:
                yield
            finally:
                pool.close()
                await pool.wait_closed()
        logger.info("Service « chat » arrêté")

    app = FastAPI(title="Chat RAG", version="0.4.0", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:  # noqa: ARG001
        # Le détail par défaut de FastAPI recopie les valeurs reçues (message) : seulement les champs
        champs = sorted({".".join(map(str, e["loc"])) for e in exc.errors()})
        detail = f"Demande non conforme (champs : {', '.join(champs)})."
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/chat", dependencies=[Depends(authenticated)])
    async def chat(body: ServiceRequest, request: Request) -> TaskReply:
        reply = await execute(request.app.state.service.handle, body, settings.handler_timeout_s)
        logger.info("Job %s traité : %s", body.job_id, reply.status)
        return reply

    return app
