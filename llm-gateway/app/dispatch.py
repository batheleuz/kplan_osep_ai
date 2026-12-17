"""Dispatch de toutes les demandes d'IA vers les micro-services, d'après l'annuaire (`services.yaml`).

Pour chaque requête, la passerelle :
1. cherche la tâche dans l'annuaire (tâche inconnue : 422) et, pour une tâche qui le permet (chat RAG), évalue si
   l'externe est permis (deux verrous). La passerelle n'a aucune base de données et ne valide pas les `payload`
   (chaque service valide les siens) ; les services choisissent eux-mêmes leurs modèles ;
2. transmet la demande au service, selon le transport de la tâche :
   - RabbitMQ : publication dans la file du service (exchange direct, clé de routage = nom de la tâche), puis
     réponse `TaskReply` lue dans sa file de réponse ;
   - HTTP : `POST` à l'endpoint déclaré, lancé en tâche de fond. Format `task_reply` : corps `ServiceRequest`, réponse
     `TaskReply`. Format `http` : corps = payload, réponse traduite (2xx : `succeeded`, résultat = corps JSON ;
     sinon `failed`, erreur = `detail` du service, code dans `service_status`) ;
3. renvoie le résultat à l'utilisateur : directement s'il arrive dans le délai d'attente de la classe de latence,
   sinon via GET /v1/tasks/{job_id} (délai : `wait_s` de la tâche dans l'annuaire, sinon celui de sa classe de latence).
   Le comportement public est le même pour tous les transports.

Limite actuelle : les jobs sont suivis en mémoire. Ils sont donc perdus au redémarrage, et la passerelle ne doit
tourner qu'en une seule instance, sinon une instance peut consommer la réponse destinée à une autre.
"""

import asyncio
import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import aio_pika
import httpx
from aio_pika.abc import AbstractExchange, AbstractIncomingMessage, AbstractRobustConnection
from pydantic import ValidationError

from app.audit import audit
from app.catalog import BackendReason, Catalog, Latency, ReplyFormat, TaskSpec, Transport, backend_reason
from app.config import Settings
from app.messages import Backend, ServiceRequest, TaskMessage, TaskReply, invalid_fields

JobStatus = Literal["pending", "succeeded", "failed"]
ERROR_MAX_CHARS = 300


def _identifier(value: Any) -> str | None:
    """Identifiant journalisable (le payload n'est pas validé par la passerelle) : entier ou chaîne courte, sinon
    rien."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str) and 0 < len(value) <= 64:
        return value
    return None


def service_error(response: httpx.Response) -> str:
    """Message d'erreur d'un service au format `http` : son `detail` (texte public du service, sans valeurs reçues),
    ou les champs en erreur d'une validation (jamais les valeurs), sinon le code HTTP."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()[:ERROR_MAX_CHARS]
    if isinstance(detail, list):
        fields = sorted({
            ".".join(str(p) for p in e.get("loc", [])[1:] or e.get("loc", []))
            for e in detail if isinstance(e, dict)
        } - {""})
        if fields:
            return f"Demande non conforme (champs : {', '.join(fields)})."[:ERROR_MAX_CHARS]
    return f"Le service a répondu HTTP {response.status_code}."


class DispatchError(Exception):
    """Échec du dispatch, avec le code HTTP à renvoyer au client."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(slots=True)
class Job:
    job_id: str
    task: str
    # Chat RAG : génération réellement utilisée, connue à la réponse (None pour les autres services)
    backend: Backend | None = None
    model: str | None = None
    fallback_used: bool = False
    service_status: int | None = None  # format `http` : code HTTP renvoyé par le service
    created: float = field(default_factory=time.monotonic)
    completed: float | None = None
    status: JobStatus = "pending"
    result: Any = None
    error: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)


class JobStore:
    """Suivi des tâches et de leurs résultats, en mémoire, avec durée de vie limitée."""

    def __init__(self, ttl_s: float) -> None:
        self.ttl_s = ttl_s
        self._jobs: dict[str, Job] = {}

    def _purge(self) -> None:
        limit = time.monotonic() - self.ttl_s
        for job_id in [j for j, job in self._jobs.items() if job.created < limit]:
            del self._jobs[job_id]

    def create(self, task: str) -> Job:
        self._purge()
        job = Job(job_id=str(uuid.uuid4()), task=task)
        self._jobs[job.job_id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        self._purge()
        return self._jobs.get(job_id)

    def discard(self, job_id: str) -> None:
        self._jobs.pop(job_id, None)

    def complete(
        self,
        job_id: str,
        status: JobStatus,
        result: Any,
        error: str | None,
        reply: TaskReply | None = None,
        service_status: int | None = None,
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return False
        job.status, job.result, job.error, job.service_status = status, result, error, service_status
        if reply is not None:
            job.backend, job.model, job.fallback_used = reply.backend, reply.model, reply.fallback_used
        job.completed = time.monotonic()
        job.done.set()
        return True


class Dispatcher:
    def __init__(self, settings: Settings, catalog: Catalog, http: httpx.AsyncClient | None = None) -> None:
        """`catalog` : annuaire déjà vérifié (`load_catalog`, adresses privées). `http` : remplaçable (tests)."""
        self.settings = settings
        self.catalog = catalog
        self.rmq = settings.rabbitmq

        # Par tâche RabbitMQ : une file de requêtes et une file de réponse ("<préfixe>.<tâche>")
        rmq_tasks = [name for name, spec in catalog.tasks.items() if spec.transport is Transport.RABBITMQ]
        if self.rmq.queue_prefix == self.rmq.reply_queue_prefix:
            raise ValueError("RABBITMQ__QUEUE_PREFIX et RABBITMQ__REPLY_QUEUE_PREFIX doivent être différents.")
        self.queues = {t: f"{self.rmq.queue_prefix}.{t}" for t in rmq_tasks}
        self.reply_queues = {t: f"{self.rmq.reply_queue_prefix}.{t}" for t in rmq_tasks}
        # Par tâche HTTP : l'adresse de son endpoint
        self.endpoints = {
            name: catalog.service(spec).endpoint(spec.path)
            for name, spec in catalog.tasks.items()
            if spec.transport is Transport.HTTP
        }
        # Pas de redirection suivie : un service ne peut pas renvoyer la demande ailleurs. Délais et jeton par appel.
        self.http = http or httpx.AsyncClient(follow_redirects=False)
        self._calls: set[asyncio.Task] = set()  # appels HTTP en cours (références gardées jusqu'à leur fin)

        jobs = settings.jobs
        self.wait_timeouts: dict[Latency, float] = {
            Latency.REALTIME: jobs.wait_timeout_realtime_s,
            Latency.ASYNC: jobs.wait_timeout_async_s,
        }
        self.jobs = JobStore(jobs.results_ttl_s)
        self._connection: AbstractRobustConnection | None = None
        self._exchange: AbstractExchange | None = None
        self._lock = asyncio.Lock()

    # --- Connexion et topologie ---------------------------------------------------------------

    async def connect(self) -> AbstractExchange | None:
        """Connexion paresseuse : déclaration idempotente de la topologie et écoute des files de réponse. None si
        l'annuaire n'a aucune tâche RabbitMQ."""
        if not self.queues:
            return None
        async with self._lock:
            if self._exchange is not None:
                return self._exchange
            connection = None
            try:
                connection = await aio_pika.connect_robust(
                    host=self.rmq.host,
                    port=self.rmq.port,
                    login=self.rmq.username,
                    password=self.rmq.password.get_secret_value(),
                    virtualhost=self.rmq.vhost,
                    ssl=self.rmq.tls,
                    timeout=self.rmq.connect_timeout_s,
                )
                # Confirmations de publication + erreur si le message n'est routé vers aucune file
                channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
                exchange = await channel.declare_exchange(
                    self.rmq.exchange, aio_pika.ExchangeType.DIRECT, durable=True
                )
                # Files durables déclarées d'avance : aucun message perdu si un service n'est pas démarré
                for task, name in self.queues.items():
                    queue = await channel.declare_queue(name, durable=True)
                    await queue.bind(exchange, routing_key=task)
                for name in self.reply_queues.values():
                    reply_queue = await channel.declare_queue(name, durable=True)
                    await reply_queue.consume(self._on_reply)
            except Exception as e:
                if connection is not None:
                    await connection.close()
                audit("rabbitmq.injoignable", logging.WARNING, raison=type(e).__name__)
                raise DispatchError(503, "File de messages RabbitMQ injoignable.") from e
            self._connection, self._exchange = connection, exchange
            return exchange

    def rabbitmq_connected(self) -> bool | None:
        """None : aucune tâche RabbitMQ dans l'annuaire."""
        if not self.queues:
            return None
        return self._connection is not None and not self._connection.is_closed

    async def services_reachable(self) -> dict[str, bool]:
        """Healthcheck de chaque service HTTP de l'annuaire (en parallèle)."""

        async def check(service) -> bool:
            try:
                response = await self.http.get(service.endpoint(service.health), timeout=2.0)
            except httpx.HTTPError:
                return False
            return response.status_code == 200

        services = list(self.catalog.services.values())
        results = await asyncio.gather(*(check(s) for s in services))
        return {s.name: ok for s, ok in zip(services, results, strict=True)}

    # --- Réponses des services ----------------------------------------------------------------

    @staticmethod
    def _parse_reply(body: bytes) -> tuple[TaskReply | None, str | None]:
        """Valide une réponse `TaskReply`. Renvoie (réponse, None) ou (None, erreur citant seulement les champs)."""
        try:
            return TaskReply.model_validate_json(body), None
        except ValidationError as e:
            return None, f"Réponse du service non conforme (champs : {invalid_fields(e)})."

    def _finish(
        self,
        job_id: str | None,
        status: JobStatus,
        result: Any,
        error: str | None,
        source: str,
        conforme: bool | None,
        reply: TaskReply | None = None,
        service_status: int | None = None,
    ) -> None:
        """Termine le job et journalise `tache.terminee`. `conforme` : la réponse respecte le format attendu (None :
        aucune réponse exploitable, ex. délai dépassé)."""
        if not job_id or not self.jobs.complete(job_id, status, result, error, reply, service_status):
            # Requête inconnue : expirée, ou envoyée avant un redémarrage de la passerelle
            audit("reponse.ignoree", logging.WARNING, job_id=job_id, source=source)
            return
        job = self.jobs.get(job_id)
        audit(
            "tache.terminee",
            logging.INFO if status == "succeeded" else logging.WARNING,
            job_id=job_id,
            tache=job.task,
            statut=status,
            moteur=job.backend.value if job.backend else None,
            modele=job.model,  # réellement utilisé (chat RAG : choisi par le service, celui du repli s'il s'est replié)
            repli=job.fallback_used,
            statut_service=service_status,
            duree_ms=int((job.completed - job.created) * 1000),
            reponse_conforme=conforme,
            erreur=error,  # message du service ou de la passerelle, tronqué ; jamais le `result`
        )

    def _finish_reply(self, job_id: str | None, reply: TaskReply | None, error: str | None, source: str) -> None:
        if reply is None:
            self._finish(job_id, "failed", None, error, source, conforme=False)
        else:
            self._finish(job_id, reply.status, reply.result, reply.error, source, conforme=True, reply=reply)

    async def _on_reply(self, message: AbstractIncomingMessage) -> None:
        # Le message est acquitté en sortie du bloc, même s'il est inexploitable (pas de boucle de rejeu)
        async with message.process(ignore_processed=True):
            reply, error = self._parse_reply(message.body)
            job_id = message.correlation_id or (reply.job_id if reply else None)
            self._finish_reply(job_id, reply, error, message.routing_key)

    async def _call_service(self, job: Job, spec: TaskSpec, body: bytes) -> None:
        """Appel HTTP d'un service, en tâche de fond : termine toujours le job. Lève DispatchError(503) si le
        service est injoignable (la demande n'a pas été reçue)."""
        service = self.catalog.service(spec)
        headers = {"Content-Type": "application/json"}
        if service.api_key is not None:
            headers["Authorization"] = f"Bearer {service.api_key.get_secret_value()}"
        try:
            response = await self.http.post(
                self.endpoints[job.task], content=body, headers=headers,
                timeout=httpx.Timeout(spec.timeout_s, connect=service.connect_timeout_s),
            )
        except httpx.ConnectError as e:
            self.jobs.complete(job.job_id, "failed", None, "Service injoignable.")
            audit("service.injoignable", logging.WARNING, job_id=job.job_id, tache=job.task, raison=type(e).__name__)
            raise DispatchError(503, f"Service « {service.name} » injoignable.") from e
        except httpx.TimeoutException:
            self._finish(job.job_id, "failed", None, "Délai d'appel du service dépassé.", "http", conforme=None)
            return
        except httpx.HTTPError as e:
            error = f"Échec de l'appel du service ({type(e).__name__})."
            self._finish(job.job_id, "failed", None, error, "http", conforme=None)
            return

        if spec.format is ReplyFormat.HTTP:
            self._finish_http(job, response)
            return
        if response.status_code != 200:
            # Le corps n'est pas repris : il peut recopier une partie de la demande
            error = f"Le service a répondu HTTP {response.status_code}."
            self._finish(job.job_id, "failed", None, error, "http", conforme=None)
            return
        reply, error = self._parse_reply(response.content)
        if reply is not None and reply.job_id != job.job_id:
            reply, error = None, "Réponse du service non conforme (champs : job_id)."
        self._finish_reply(job.job_id, reply, error, "http")

    def _finish_http(self, job: Job, response: httpx.Response) -> None:
        """Format `http` : 2xx → succeeded (résultat = corps JSON) ; sinon failed (erreur = `detail` du service)."""
        code = response.status_code
        if 200 <= code < 300:
            try:
                result = response.json() if response.content else None
            except ValueError:
                error = "Réponse du service non conforme (JSON invalide)."
                self._finish(job.job_id, "failed", None, error, "http", conforme=False, service_status=code)
                return
            self._finish(job.job_id, "succeeded", result, None, "http", conforme=True, service_status=code)
            return
        self._finish(job.job_id, "failed", None, service_error(response), "http", conforme=True, service_status=code)

    # --- Point d'entrée -----------------------------------------------------------------------

    async def dispatch(
        self, task: str, payload: dict[str, Any], *, external_authorized: bool = False, user_id: str | None = None
    ) -> Job:
        """Transmet la demande au service (RabbitMQ ou HTTP), puis attend sa réponse (`wait_s` de la tâche, sinon le
        délai de sa classe de latence). Renvoie le job : terminé si la réponse est arrivée, sinon `pending`."""
        spec = self.catalog.task(task)
        if spec is None:
            known = ", ".join(sorted(self.catalog.tasks))
            raise DispatchError(422, f"Tâche inconnue (tâches disponibles : {known}).")
        http = spec.transport is Transport.HTTP
        if spec.requires_user and not user_id:
            raise DispatchError(422, f"`user_id` obligatoire pour la tâche « {task} ».")
        reason = backend_reason(spec, self.settings.external_llm, external_authorized=external_authorized)
        wait_s = spec.wait_s or self.wait_timeouts[spec.latency]
        external_allowed = reason is BackendReason.EXTERNE_AUTORISE

        exchange = None if http else await self.connect()
        # Job enregistré AVANT l'envoi : la réponse peut arriver très vite
        job = self.jobs.create(task)
        created_at = datetime.now(UTC)
        # Décision de routage journalisée AVANT l'envoi (ordre garanti avant la réponse).
        # Jamais le payload : seulement des métadonnées.
        audit(
            "tache.routee",
            job_id=job.job_id,
            tache=task,
            service=spec.service,
            latence=spec.latency.value,
            transport=spec.transport.value,
            destination=self.endpoints[task] if http else self.queues[task],
            externe_permis=external_allowed,
            raison_moteur=reason.value,
            autorisation_externe_demandee=external_authorized,
            utilisateur=user_id,
            identifiant=_identifier(payload.get("id")),  # `id` du payload s'il y en a un (document, projet…)
        )

        if http:
            if spec.format is ReplyFormat.TASK_REPLY:
                body = ServiceRequest(
                    job_id=job.job_id, task=task, created_at=created_at, user_id=user_id,
                    external_allowed=external_allowed, payload=payload,
                ).model_dump_json().encode()
            else:
                body = json.dumps(payload, ensure_ascii=False).encode()
            call = asyncio.create_task(self._call_service(job, spec, body))
            self._calls.add(call)
            call.add_done_callback(self._call_done)
            await asyncio.wait({call}, timeout=wait_s)
            if call.done() and isinstance(call.exception(), DispatchError):
                self.jobs.discard(job.job_id)  # la demande n'a pas été reçue : pas de job à consulter
                raise call.exception()
        else:
            message = TaskMessage(
                job_id=job.job_id, task=task, created_at=created_at, reply_to=self.reply_queues[task], payload=payload,
            )
            await self._publish(exchange, job, message)
            with contextlib.suppress(TimeoutError):  # pas de réponse dans le délai : 202 + job_id
                await asyncio.wait_for(job.done.wait(), timeout=wait_s)
        if not job.done.is_set():
            # Toujours en cours : l'utilisateur consultera GET /v1/tasks/{job_id}
            audit("tache.en_attente", job_id=job.job_id, tache=task, attente_s=wait_s)
        return job

    def _call_done(self, call: asyncio.Task) -> None:
        self._calls.discard(call)
        if not call.cancelled():
            call.exception()  # déjà traitée (job terminé, audit) : évite l'avertissement « never retrieved »

    async def _publish(self, exchange: AbstractExchange, job: Job, envelope: TaskMessage) -> None:
        message = aio_pika.Message(
            envelope.model_dump_json().encode(),
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=job.job_id,
            correlation_id=job.job_id,
            reply_to=envelope.reply_to,
            type=job.task,
            timestamp=envelope.created_at,
            app_id="llm-gateway",
        )
        try:
            await exchange.publish(message, routing_key=job.task, mandatory=True)
        except Exception as e:
            self.jobs.discard(job.job_id)
            audit(
                "tache.publication_echouee", logging.ERROR, job_id=job.job_id, tache=job.task, raison=type(e).__name__
            )
            raise DispatchError(503, "Publication RabbitMQ non confirmée.") from e

    async def close(self) -> None:
        for call in list(self._calls):
            call.cancel()
        await asyncio.gather(*self._calls, return_exceptions=True)
        await self.http.aclose()
        if self._connection is not None:
            await self._connection.close()
