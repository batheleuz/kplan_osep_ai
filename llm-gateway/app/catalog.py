"""Annuaire des services (`services.yaml`) et autorisation du LLM externe.

La tâche est déclarée par l'appelant, jamais devinée : son nom désigne une entrée de l'annuaire, qui fixe
- le transport vers le service : RabbitMQ (file de requêtes et file de réponse) ou HTTP (adresse de l'endpoint) ;
- la classe de latence : le délai pendant lequel la passerelle attend la réponse avant de renvoyer un `job_id` ;
- pour HTTP, le format d'échange : `task_reply` (enveloppe `ServiceRequest`, réponse `TaskReply`) ou `http` (le
  payload est le corps, la réponse HTTP est traduite) ;
- si le service peut recevoir la permission du LLM externe.

La passerelle ne connaît rien d'autre des services : ajouter un service ou un endpoint se fait dans l'annuaire, sans
code. Seules les tâches déclarées sont acceptées, et le client ne fournit jamais d'adresse ni de chemin.
"""

import os
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from app.config import ExternalLLMSettings
from app.sovereignty import assert_local_endpoint


class Latency(StrEnum):
    ASYNC = "asynchrone"
    REALTIME = "temps_reel"


class Transport(StrEnum):
    """Moyen d'atteindre le service : file RabbitMQ (requête/réponse) ou appel HTTP direct."""

    RABBITMQ = "rabbitmq"
    HTTP = "http"


class ReplyFormat(StrEnum):
    """Échange HTTP avec le service."""

    TASK_REPLY = "task_reply"  # corps `ServiceRequest`, réponse `TaskReply` (chat RAG)
    HTTP = "http"  # corps = payload ; 2xx : succeeded (résultat = corps), sinon failed (erreur = `detail`)


class CatalogError(Exception):
    """Annuaire invalide : démarrage refusé."""


TASK_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ServiceSpec(_Entry):
    name: str
    url: str
    api_key: SecretStr | None = None  # valeur de la variable `api_key_env`
    health: str = "/health"
    connect_timeout_s: float = Field(default=5.0, gt=0)

    @field_validator("api_key")
    @classmethod
    def _longueur(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 16:
            raise ValueError("jeton trop court (16 caractères au moins)")
        return value

    def endpoint(self, path: str) -> str:
        return self.url.rstrip("/") + path


class TaskSpec(_Entry):
    name: str
    transport: Transport
    latency: Latency
    service: str | None = None
    path: str | None = None
    format: ReplyFormat = ReplyFormat.HTTP
    timeout_s: float = Field(default=300.0, gt=0)
    # Attente de la réponse par POST /v1/tasks avant 202 + job_id ; None : délai de la classe de latence
    wait_s: float | None = Field(default=None, gt=0)
    external: bool = False

    @field_validator("path")
    @classmethod
    def _chemin(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("/") or ".." in value or "?" in value or "#" in value):
            raise ValueError("chemin absolu sans « .. », « ? » ni « # » attendu")
        return value

    @model_validator(mode="after")
    def _coherence(self) -> Self:
        if not TASK_NAME.match(self.name):
            raise ValueError("nom invalide (« service » ou « service.opération », minuscules, chiffres, _)")
        http = self.transport is Transport.HTTP
        if http and (self.service is None or self.path is None):
            raise ValueError("une tâche HTTP déclare `service` et `path`")
        if not http and (self.service is not None or self.path is not None):
            raise ValueError("une tâche RabbitMQ ne déclare ni `service` ni `path`")
        if http and self.wait_s is not None and self.wait_s > self.timeout_s:
            raise ValueError("`wait_s` dépasse `timeout_s` : l'appel serait interrompu avant la fin de l'attente")
        if self.external and (self.latency is not Latency.REALTIME or self.format is not ReplyFormat.TASK_REPLY):
            raise ValueError("`external` exige une tâche temps réel au format task_reply")
        return self

    @property
    def requires_user(self) -> bool:
        """`user_id` obligatoire : il est transmis dans l'enveloppe `ServiceRequest`."""
        return self.transport is Transport.HTTP and self.format is ReplyFormat.TASK_REPLY


class Catalog(BaseModel):
    model_config = ConfigDict(frozen=True)

    services: Mapping[str, ServiceSpec]
    tasks: Mapping[str, TaskSpec]

    def task(self, name: str) -> TaskSpec | None:
        return self.tasks.get(name)

    def service(self, task: TaskSpec) -> ServiceSpec:
        return self.services[task.service]


def _expand(value: Any, env: Mapping[str, str]) -> Any:
    """Remplace `${VAR}` et `${VAR:-défaut}` dans les chaînes (récursivement)."""
    if isinstance(value, dict):
        return {k: _expand(v, env) for k, v in value.items()}
    if not isinstance(value, str):
        return value

    def replace(match: re.Match) -> str:
        name, default = match.group(1), match.group(2)
        found = env.get(name)
        if found:
            return found
        if default is not None:
            return default
        raise CatalogError(f"variable {name} non définie (référencée par l'annuaire)")

    return _VARIABLE.sub(replace, value)


def environment(env_file: str | Path = ".env") -> dict[str, str]:
    """Variables vues par l'annuaire : celles du .env de la passerelle, surchargées par l'environnement."""
    values = {k: v for k, v in dotenv_values(env_file).items() if v is not None}
    return values | dict(os.environ)


def load_catalog(path: str | Path, env: Mapping[str, str]) -> Catalog:
    """Lit et vérifie l'annuaire. Lève CatalogError (fichier absent ou invalide, variable manquante) ou
    SovereigntyError (adresse d'un service publique)."""
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))  # safe_load : aucun objet Python construit
    except (OSError, yaml.YAMLError) as e:
        raise CatalogError(f"annuaire {path} illisible ({e})") from e
    if not isinstance(raw, dict):
        raise CatalogError(f"annuaire {path} : sections `services` et `tasks` attendues")
    unknown = set(raw) - {"services", "tasks"}
    if unknown:
        raise CatalogError(f"annuaire {path} : sections inconnues {sorted(map(str, unknown))}")
    services: dict[str, ServiceSpec] = {}
    for name, entry in _section(raw, "services", path).items():
        entry = _expand(dict(entry), env)
        key_env = entry.pop("api_key_env", None)
        key = (env.get(key_env) or "").strip() if key_env else ""
        try:
            services[name] = ServiceSpec(name=name, api_key=key or None, **entry)
        except ValidationError as e:
            raise CatalogError(f"annuaire, service « {name} » : {_fields(e)}") from e
        assert_local_endpoint(services[name].url)  # les demandes des utilisateurs lui sont envoyées
    tasks: dict[str, TaskSpec] = {}
    for name, entry in _section(raw, "tasks", path).items():
        try:
            tasks[name] = TaskSpec(name=name, **_expand(dict(entry), env))
        except ValidationError as e:
            raise CatalogError(f"annuaire, tâche « {name} » : {_fields(e)}") from e
        if tasks[name].service is not None and tasks[name].service not in services:
            raise CatalogError(f"annuaire, tâche « {name} » : service « {tasks[name].service} » non déclaré")
    if not tasks:
        raise CatalogError(f"annuaire {path} : aucune tâche déclarée")
    return Catalog(services=services, tasks=tasks)


def _section(raw: dict, key: str, path: str | Path) -> dict[str, dict]:
    """Section `services` ou `tasks` : des entrées nommées, chacune un ensemble de clés (vide si absente)."""
    section = raw.get(key) or {}
    if not isinstance(section, dict):
        raise CatalogError(f"annuaire {path} : `{key}` doit associer des noms à des entrées")
    for name, entry in section.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            raise CatalogError(f"annuaire {path}, {key} « {name} » : entrée invalide (clés attendues)")
    return section


def _fields(error: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'entrée'} : {e['msg']}" for e in error.errors())


class BackendReason(StrEnum):
    """Raison de la décision sur l'externe, journalisée pour chaque demande (audit de souveraineté)."""

    TACHE_ASYNCHRONE = "tache_asynchrone"  # tâche asynchrone : jamais l'externe
    TACHE_SANS_EXTERNE = "tache_sans_externe"  # tâche temps réel non déclarée `external` dans l'annuaire
    EXTERNE_DESACTIVE = "externe_desactive"  # EXTERNAL_LLM__ENABLED=false
    VERROU_CONFIG_FERME = "verrou_config_ferme"  # EXTERNAL_LLM__ALLOW_DOCUMENT_CONTEXT=false
    AUTORISATION_ABSENTE = "autorisation_absente"  # external_authorized absent ou faux dans la requête
    EXTERNE_AUTORISE = "externe_autorise"  # toutes les conditions réunies


def backend_reason(task: TaskSpec, external: ExternalLLMSettings, *, external_authorized: bool) -> BackendReason:
    """Évalue les conditions de l'externe dans l'ordre et renvoie la première qui manque. Seule source de la
    décision : le service reçoit `external_allowed=True` seulement pour `EXTERNE_AUTORISE`.

    Le chat RAG envoie par nature des extraits documentaires au modèle de génération. L'externe n'est donc permis que
    si toutes les conditions sont réunies :
    - la tâche est temps réel et déclarée `external` dans l'annuaire (le chat RAG) ;
    - l'API externe est activée (`EXTERNAL_LLM__ENABLED`) ;
    - verrou 1 : la configuration autorise les extraits documentaires (`EXTERNAL_LLM__ALLOW_DOCUMENT_CONTEXT`) ;
    - verrou 2 : la requête porte l'autorisation `external_authorized=True`.
    """
    if task.latency is not Latency.REALTIME:
        return BackendReason.TACHE_ASYNCHRONE
    if not task.external:
        return BackendReason.TACHE_SANS_EXTERNE
    if not external.enabled:
        return BackendReason.EXTERNE_DESACTIVE
    if not external.allow_document_context:
        return BackendReason.VERROU_CONFIG_FERME
    if not external_authorized:
        return BackendReason.AUTORISATION_ABSENTE
    return BackendReason.EXTERNE_AUTORISE
