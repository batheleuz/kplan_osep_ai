"""API HTTP du service (documentation interactive : `/docs`). Tous les endpoints sont synchrones pour l'appelant :
la réponse contient le résultat final. L'appelant n'envoie que l'identifiant ; le service lit le reste dans la base
OSEP.

- `POST /v1/warnings` `{id}` : points d'attention d'un projet (sans LLM).
- `POST /v1/reports` `{type, scope, id}` : synthèse exécutive ou rapport narratif d'un projet ou d'un programme
  (LLM, effort moyen).
- `POST /v1/alerts/summary` `{scope, id}` : synthèse des points d'attention d'un projet ou d'un programme (LLM,
  effort faible).
- `GET /health` : sans authentification (healthcheck).

Erreurs : 400 entrée invalide (champs et messages de validation, jamais les valeurs reçues), 401 clé absente ou
invalide, 404 projet ou programme introuvable, 502 rédaction impossible après les relances (ou réponse vide),
503 base OSEP injoignable, 504 délai total de rédaction dépassé.
"""

import asyncio
import logging
import secrets
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from reporting.attention import all_points, count_points, digest, project_points, sort_points
from reporting.composition import NO_POINTS_SCOPE, alerts_messages, report_messages, scope_label
from reporting.config import Settings
from reporting.llm import Effort, LLMError, Writer
from reporting.models import Program, ProjectDetail
from reporting.prompts import FORMAT_VERSION, PROMPT_VERSION
from reporting.rendering import clean_text, narrative_html, to_safe_html
from reporting.repository import DatabaseError, OsepRepository
from reporting.schemas import (
    AlertsSummaryRequest,
    AlertsSummaryResponse,
    EntityRef,
    ReportRequest,
    ReportResponse,
    ReportType,
    Scope,
    WarningsRequest,
    WarningsResponse,
)
from reporting.sovereignty import assert_local_endpoint

logger = logging.getLogger(__name__)

LLM_UNAVAILABLE = "Le service de rédaction est momentanément indisponible. Veuillez réessayer."
LLM_TIMEOUT = "La rédaction a pris trop de temps. Veuillez réessayer."
DB_UNAVAILABLE = "La base OSEP est momentanément injoignable. Veuillez réessayer."
NOT_FOUND = {"project": "Projet introuvable.", "program": "Programme introuvable."}


def utc_today() -> date:
    return datetime.now(UTC).date()  # heure du Sénégal = UTC


def create_app(
    settings: Settings,
    writer: Writer | None = None,
    repository: OsepRepository | None = None,
    today: Callable[[], date] = utc_today,
) -> FastAPI:
    """`writer`, `repository` et `today` sont remplaçables (tests)."""
    api_key = settings.server.api_key.get_secret_value().encode() if settings.server.api_key else None
    bearer = HTTPBearer(auto_error=False)

    def authenticated(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:  # noqa: B008
        if api_key is None:
            return
        if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), api_key):
            raise HTTPException(401, "Clé d'API absente ou invalide.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if api_key is None:
            logger.warning("SERVER__API_KEY vide : authentification de l'API désactivée (dev seulement)")
        owned_writer, owned_repository = writer is None, repository is None
        if owned_writer:
            assert_local_endpoint(settings.llm.base_url)  # démarrage refusé si le LLM n'est pas sur une adresse privée
        app.state.writer = writer or Writer(settings.llm, settings.cache)
        app.state.repository = repository or OsepRepository(
            settings.osep_db, settings.status_labels, settings.default_currency
        )
        if owned_repository:
            await app.state.repository.open()  # démarrage refusé si la base n'est pas sur une adresse privée
        logger.info(
            "Service « reporting » prêt : http://%s:%d (modèle %s)",
            settings.server.host, settings.server.port, settings.llm.model,
        )
        try:
            yield
        finally:
            if owned_writer:
                await app.state.writer.close()
            if owned_repository:
                await app.state.repository.close()
        logger.info("Service « reporting » arrêté")

    app = FastAPI(
        title="Rapports OSEP",
        version="0.1.0",
        description="Points d'attention déterministes et textes rédigés par le LLM interne à partir de données "
        "calculées. Le code calcule, le LLM rédige.",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:  # noqa: ARG001
        # Détail Pydantic sans les valeurs reçues (`input`, `ctx`) : elles n'ont rien à faire dans les réponses
        detail = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse(status_code=400, content={"detail": detail})

    async def redact(request: Request, system: str, user: str, effort: Effort) -> tuple[str, str]:
        try:
            async with asyncio.timeout(settings.total_timeout_s):
                return await request.app.state.writer.write(system, user, effort)
        except TimeoutError:
            logger.error("Rédaction interrompue : délai total de %.0f s dépassé", settings.total_timeout_s)
            raise HTTPException(504, LLM_TIMEOUT) from None
        except LLMError as e:
            logger.error("Rédaction impossible : %s", e)
            raise HTTPException(502, LLM_UNAVAILABLE) from None

    async def load(request: Request, scope: Scope, entity_id: int) -> ProjectDetail | Program:
        """Projet ou programme lu dans la base OSEP (404 s'il n'existe pas, 503 si la base ne répond pas)."""
        repo: OsepRepository = request.app.state.repository
        try:
            entity = await (repo.project(entity_id) if scope == "project" else repo.program(entity_id))
        except DatabaseError as e:
            logger.error("Lecture de la base OSEP impossible : %s", e)
            raise HTTPException(503, DB_UNAVAILABLE) from None
        if entity is None:
            raise HTTPException(404, NOT_FOUND[scope])
        return entity

    def entity_points(entity: ProjectDetail | Program, day: date, *, with_entity: bool = True):
        if isinstance(entity, Program):
            return all_points(entity.projects, day, settings.attention, settings.amounts)
        return sort_points(project_points(entity, day, settings.attention, settings.amounts, with_entity=with_entity))

    def ref(entity: ProjectDetail | Program) -> EntityRef:
        return EntityRef(id=entity.id, name=entity.name, acronym=entity.acronym)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/warnings", dependencies=[Depends(authenticated)])
    async def warnings(body: WarningsRequest, request: Request) -> WarningsResponse:
        project = await load(request, "project", body.id)
        points = entity_points(project, today())
        logger.info("Points d'attention (projet %d) : %d points", project.id, len(points))
        return WarningsResponse(
            entity=ref(project),
            warnings=points,
            counts=count_points(points),
            digest=digest(points, settings.attention),
            computed_at=datetime.now(UTC),
        )

    @app.post("/v1/reports", dependencies=[Depends(authenticated)])
    async def reports(body: ReportRequest, request: Request) -> ReportResponse:
        started, day = time.monotonic(), today()
        entity = await load(request, body.scope, body.id)
        # Rapport d'un projet : ses propres points, sans entité ; d'un programme : ceux de ses projets
        points = entity_points(entity, day, with_entity=False)
        system, user = report_messages(body.type, entity, points, settings, day)
        markdown, model = await redact(request, system, user, "medium")
        html = narrative_html(markdown) if body.type == ReportType.NARRATIVE_REPORT else to_safe_html(markdown)
        logger.info(
            "Rapport %s (%s %d) : %d points, modèle %s, %d ms",
            body.type.value, body.scope, entity.id, len(points), model, (time.monotonic() - started) * 1000,
        )
        return ReportResponse(
            type=body.type,
            scope=body.scope,
            entity=ref(entity),
            markdown=markdown,
            html=html,
            warnings=points,
            generated_at=datetime.now(UTC),
            model=model,
            prompt_version=PROMPT_VERSION,
        )

    @app.post("/v1/alerts/summary", dependencies=[Depends(authenticated)])
    async def alerts_summary(body: AlertsSummaryRequest, request: Request) -> AlertsSummaryResponse:
        started, day = time.monotonic(), today()
        entity = await load(request, body.scope, body.id)
        points = entity_points(entity, day)
        if points:
            system, user = alerts_messages(scope_label(entity), points, settings, day)
            markdown, model = await redact(request, system, user, "low")
            markdown = clean_text(markdown)
        else:  # rien à synthétiser : texte fixe, sans appel au LLM
            markdown, model = NO_POINTS_SCOPE, None
        logger.info(
            "Synthèse des points d'attention (%s %d) : %d points, modèle %s, %d ms",
            body.scope, entity.id, len(points), model or "aucun", (time.monotonic() - started) * 1000,
        )
        return AlertsSummaryResponse(
            scope=body.scope,
            entity=ref(entity),
            summary_markdown=markdown,
            summary_html=to_safe_html(markdown),
            counts=count_points(points),
            digest=digest(points, settings.attention),
            format_version=FORMAT_VERSION,
            warnings_count=len(points),
            generated_at=datetime.now(UTC),
            model=model,
        )

    return app
