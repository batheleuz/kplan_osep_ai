import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.audit import setup_audit_logging
from app.catalog import environment, load_catalog
from app.config import get_settings
from app.dispatch import Dispatcher, DispatchError, Job
from app.schemas import TaskRequest, TaskResult


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_audit_logging(settings.log_level)
    # Annuaire vérifié au démarrage (refusé si invalide ou si l'adresse d'un service est publique)
    catalog = load_catalog(settings.services_file, environment())
    app.state.dispatcher = Dispatcher(settings, catalog)
    # Tentative au démarrage, non bloquante : échec déjà journalisé (rabbitmq.injoignable), nouvel essai au 1er dispatch
    with contextlib.suppress(DispatchError):
        await app.state.dispatcher.connect()
    yield
    await app.state.dispatcher.close()


app = FastAPI(title="LLM Gateway", version="0.11.0", lifespan=lifespan)


@app.get("/health")
async def health(request: Request):
    dispatcher: Dispatcher = request.app.state.dispatcher
    connected = dispatcher.rabbitmq_connected()  # None : aucune tâche RabbitMQ
    services = await dispatcher.services_reachable()
    healthy = connected is not False and all(services.values())
    return {
        "status": "ok" if healthy else "degraded",
        "rabbitmq": {"connected": connected},
        "services": {name: {"reachable": ok} for name, ok in services.items()},
    }


@app.get("/v1/catalog")
async def catalog(request: Request):
    """Tâches acceptées par `POST /v1/tasks` (annuaire), sans les adresses des services."""
    tasks = request.app.state.dispatcher.catalog.tasks
    return {
        "tasks": [
            {"task": name, "transport": spec.transport.value, "latency": spec.latency.value,
             "user_id_required": spec.requires_user}
            for name, spec in sorted(tasks.items())
        ]
    }


# Code HTTP selon l'état d'une tâche
JOB_HTTP_STATUS = {"pending": 202, "succeeded": 200, "failed": 502}


def job_response(job: Job) -> JSONResponse:
    body = TaskResult(
        job_id=job.job_id,
        task=job.task,
        status=job.status,
        backend=job.backend,
        model=job.model,
        fallback_used=job.fallback_used,
        service_status=job.service_status,
        result=job.result,
        error=job.error,
    )
    return JSONResponse(status_code=JOB_HTTP_STATUS[job.status], content=body.model_dump(mode="json"))


TASK_RESPONSES = {
    200: {"model": TaskResult, "description": "Terminée avec succès"},
    202: {"model": TaskResult, "description": "Toujours en cours : consulter GET /v1/tasks/{job_id}"},
    502: {"model": TaskResult, "description": "Le service a signalé un échec"},
}


@app.post(
    "/v1/tasks",
    responses=TASK_RESPONSES
    | {422: {"description": "Tâche inconnue, requête invalide ou `user_id` manquant"},
       503: {"description": "RabbitMQ ou service injoignable"}},
)
async def submit_task(body: TaskRequest, request: Request):
    """Point d'entrée unique de toutes les demandes d'IA.

    `task` désigne une entrée de l'annuaire (`GET /v1/catalog`) ; la passerelle transmet le `payload` tel quel au
    service (file RabbitMQ ou appel HTTP), puis attend sa réponse. Si elle arrive dans le délai de la tâche (`wait_s`
    de l'annuaire, sinon `JOBS__WAIT_TIMEOUT_REALTIME_S` ou `JOBS__WAIT_TIMEOUT_ASYNC_S`), elle est renvoyée
    directement ; sinon, réponse 202 avec un `job_id`.

    - `indexation` : `payload` = `{"id"}` (identifiant du document).
    - `chat` : `user_id` obligatoire ; `payload` = `{"scope", "scope_id", "message"}`. La passerelle indique au
      service si l'externe est permis (configuration et `external_authorized`).
    - `reporting.warnings` `{"id"}`, `reporting.report` `{"type", "scope", "id"}`, `reporting.alerts_summary`
      `{"scope", "id"}` : `result` = réponse du service de rapports ; en échec, son code dans `service_status`.
    """
    dispatcher: Dispatcher = request.app.state.dispatcher
    try:
        job = await dispatcher.dispatch(
            body.task, body.payload, external_authorized=body.external_authorized, user_id=body.user_id
        )
    except DispatchError as e:
        raise HTTPException(e.status_code, e.detail) from e
    return job_response(job)


@app.get("/v1/tasks/{job_id}", responses=TASK_RESPONSES | {404: {"description": "Tâche inconnue ou expirée"}})
async def get_task(job_id: str, request: Request):
    """Consulte le résultat d'une tâche (conservé `JOBS__RESULTS_TTL_S` secondes)."""
    job = request.app.state.dispatcher.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Tâche inconnue ou expirée.")
    return job_response(job)
