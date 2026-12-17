"""Consommateur RabbitMQ du service : lit les demandes de la passerelle (`TaskMessage`) et répond (`TaskReply`).

Tourne en tâche de fond dans le processus de l'API HTTP (`api.py`) ; il peut être désactivé
(`RABBITMQ__ENABLED=false`) pour tester le service seul, par HTTP.

Garanties :
- message validé avec `TaskMessage` (non conforme : réponse `failed` si possible, sans boucle de rejeu) ;
- réponse publiée dans `reply_to` avec le même `correlation_id`, **puis** acquittement (si la réponse ne part pas,
  le message est remis dans la file) ; `prefetch` traitements en parallèle ;
- `HandlerError` : réponse `failed` avec son message ; toute autre exception : « Erreur interne du service » (détail en
  DEBUG seulement) ;
- `TransientError` : nouvel essai différé (`RetryPolicy`), puis `failed` après `max_attempts` tentatives ;
- RabbitMQ injoignable au démarrage : nouvelle tentative de connexion toutes les `RECONNECT_DELAY_S` secondes ;
- arrêt (`stop`) : plus de nouveaux messages, fin des traitements en cours.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import aio_pika
from aio_pika.abc import (
    AbstractExchange,
    AbstractIncomingMessage,
    AbstractRobustConnection,
)
from pydantic import BaseModel, SecretStr, ValidationError

from indexation.errors import HandlerError, TransientError, invalid_fields
from indexation.messages import TASK, TaskMessage, TaskReply

logger = logging.getLogger("indexation.worker")

ATTEMPTS_HEADER = "x-tentatives"
RECONNECT_DELAY_S = 5.0

Handler = Callable[[TaskMessage], Awaitable[Any]]


class RabbitMQSettings(BaseModel):
    """Section `RABBITMQ__*`."""

    enabled: bool = True  # false : API HTTP seule (tests du service sans la passerelle)
    host: str = "localhost"
    port: int = 5672
    username: str = "guest"
    password: SecretStr = SecretStr("guest")  # jamais affiché ni journalisé
    vhost: str = "/"
    tls: bool = False
    connect_timeout_s: float = 10.0
    queue: str = f"llm_gateway.tasks.{TASK}"  # nom attendu par la passerelle
    prefetch: int = 1  # demandes traitées en parallèle


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Nouvel essai différé des échecs passagers : le message est republié dans une file d'attente sans consommateur
    (`<file>.attente`), avec une expiration de `delay_s` ; RabbitMQ le renvoie ensuite en fin de file principale.
    Après `max_attempts` tentatives, réponse `failed`.

    Pas de `nack(requeue=True)` : sous RabbitMQ 4, il remet le message en tête de file sans incrémenter
    `x-delivery-count`, d'où une boucle infinie qui bloque la file (constaté le 2026-11-25)."""

    delay_s: float
    max_attempts: int


class QueueWorker:
    def __init__(
        self, handler: Handler, settings: RabbitMQSettings, *, handler_timeout_s: float, retry: RetryPolicy
    ) -> None:
        self.handler = handler
        self.settings = settings
        self.wait_queue_name = f"{settings.queue}.attente"
        self.handler_timeout_s = handler_timeout_s
        self.retry = retry
        self._connection: AbstractRobustConnection | None = None
        self._exchange: AbstractExchange | None = None
        self._inflight: set[asyncio.Task] = set()

    @property
    def connected(self) -> bool:
        return self._connection is not None and not self._connection.is_closed

    async def run(self, stop: asyncio.Event) -> None:
        r = self.settings
        while self._connection is None:
            try:
                self._connection = await aio_pika.connect_robust(
                    host=r.host, port=r.port, login=r.username, password=r.password.get_secret_value(),
                    virtualhost=r.vhost, ssl=r.tls, timeout=r.connect_timeout_s,
                )
            except Exception as e:
                logger.warning("RabbitMQ injoignable (%s) : nouvelle tentative dans %.0f s", type(e).__name__,
                               RECONNECT_DELAY_S)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=RECONNECT_DELAY_S)
                    return  # arrêt demandé avant toute connexion
                except TimeoutError:
                    continue
        async with self._connection:
            channel = await self._connection.channel(publisher_confirms=True)
            await channel.set_qos(prefetch_count=r.prefetch)
            self._exchange = channel.default_exchange
            # File d'attente sans consommateur : un message expiré revient dans la file principale
            await channel.declare_queue(
                self.wait_queue_name,
                durable=True,
                arguments={"x-dead-letter-exchange": "", "x-dead-letter-routing-key": r.queue},
            )
            queue = await channel.declare_queue(r.queue, durable=True)  # mêmes paramètres que la passerelle
            consumer_tag = await queue.consume(self._on_message)
            logger.info("File %s : écoute (prefetch=%d)", r.queue, r.prefetch)
            await stop.wait()

            logger.info("Arrêt de la file : fin des %d traitement(s) en cours", len(self._inflight))
            await queue.cancel(consumer_tag)
            if self._inflight:
                await asyncio.gather(*self._inflight, return_exceptions=True)
        logger.info("File %s : arrêtée", r.queue)

    async def _on_message(self, message: AbstractIncomingMessage) -> None:
        self._inflight.add(current := asyncio.current_task())
        try:
            await self._process(message)
        finally:
            self._inflight.discard(current)

    async def _process(self, message: AbstractIncomingMessage) -> None:
        # requeue=True : seule une erreur de publication de la réponse remonte jusqu'ici ; le message est alors
        # remis dans la file. Toutes les autres erreurs deviennent une réponse `failed`, puis le message est acquitté.
        async with message.process(requeue=True, ignore_processed=True):
            try:
                msg = TaskMessage.model_validate_json(message.body)
            except ValidationError as e:
                logger.warning("Message non conforme ignoré (champs : %s)", invalid_fields(e))
                if message.reply_to and message.correlation_id:
                    reply = TaskReply(
                        job_id=message.correlation_id, status="failed",
                        error=f"Message non conforme (champs : {invalid_fields(e)}).",
                    )
                    await self._publish(reply, message.reply_to, message.correlation_id)
                return
            attempt = int((message.headers or {}).get(ATTEMPTS_HEADER, 0)) + 1
            try:
                reply = await self._execute(msg, retry=attempt < self.retry.max_attempts)
            except TransientError as e:
                await self._postpone(message, msg, attempt, str(e))
                return
            await self._publish(reply, msg.reply_to, message.correlation_id or msg.job_id)
            logger.info("Job %s traité : %s", msg.job_id, reply.status)

    async def _execute(self, msg: TaskMessage, *, retry: bool) -> TaskReply:
        """Aucune exception ne sort d'ici, sauf `TransientError` si `retry` (nouvel essai différé)."""

        def failed(error: str) -> TaskReply:
            return TaskReply(job_id=msg.job_id, status="failed", error=error)

        if msg.task != TASK:
            return failed(f"Tâche inattendue pour ce service : {msg.task} (attendu : {TASK}).")
        try:
            result = await asyncio.wait_for(self.handler(msg), timeout=self.handler_timeout_s)
        except TransientError as e:
            if retry:
                raise
            logger.warning("Échec passager job=%s : %s", msg.job_id, e)
            return failed(str(e))
        except HandlerError as e:
            logger.warning("Échec job=%s : %s", msg.job_id, e)
            return failed(str(e))
        except TimeoutError:
            logger.warning("Délai de traitement dépassé job=%s", msg.job_id)
            return failed("Délai de traitement dépassé.")
        except Exception as e:
            # Le détail (qui peut contenir du contenu) reste dans les logs, en DEBUG
            logger.error("Erreur interne job=%s (%s)", msg.job_id, type(e).__name__)
            logger.debug("Détail de l'erreur job=%s", msg.job_id, exc_info=True)
            return failed("Erreur interne du service.")
        return TaskReply(job_id=msg.job_id, status="succeeded", result=result)

    async def _postpone(self, message: AbstractIncomingMessage, msg: TaskMessage, attempt: int, reason: str) -> None:
        """Republication confirmée dans la file d'attente PUIS acquittement : au pire un doublon, jamais de perte."""
        logger.warning(
            "Job %s : échec passager (%s), tentative %d/%d, nouvel essai dans %.0f s",
            msg.job_id, reason, attempt, self.retry.max_attempts, self.retry.delay_s,
        )
        await self._exchange.publish(
            aio_pika.Message(
                message.body,
                content_type=message.content_type,
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                correlation_id=message.correlation_id,
                reply_to=message.reply_to,
                message_id=message.message_id,
                type=message.type,
                headers={**(message.headers or {}), ATTEMPTS_HEADER: attempt},
                expiration=timedelta(seconds=self.retry.delay_s),
            ),
            routing_key=self.wait_queue_name,
        )
        await message.ack()

    async def _publish(self, reply: TaskReply, reply_to: str, correlation_id: str) -> None:
        await self._exchange.publish(
            aio_pika.Message(
                reply.model_dump_json().encode(),
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                correlation_id=correlation_id,
                type=reply.task,
            ),
            routing_key=reply_to,
        )
