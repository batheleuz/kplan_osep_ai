from functools import lru_cache

from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Aucun modèle ni clé d'API LLM ici : les services choisissent leurs modèles dans leur propre configuration. Les
# services joints en HTTP (adresse, jeton, délais) sont déclarés dans l'annuaire (`services.yaml`, `app/catalog.py`).


class ExternalLLMSettings(BaseModel):
    """Autorisation du LLM externe pour le chat RAG : deux verrous de configuration, fermés par défaut. Le modèle
    externe lui-même (URL, modèle, clé) est configuré dans le service RAG, pas ici."""

    enabled: bool = False
    # 1er verrou (global) : autorise l'envoi d'extraits documentaires à l'externe pour le chat RAG.
    # Le 2e verrou est l'autorisation `external_authorized` envoyée dans la requête publique.
    allow_document_context: bool = False


class RabbitMQSettings(BaseModel):
    """Files de messages vers les services asynchrones (transport « rabbitmq » de l'annuaire). Valeurs surchargeables
    par l'environnement."""

    # Connexion (paramètres séparés : pas d'URL à encoder, mot de passe jamais affiché ni journalisé).
    # guest/guest ne fonctionne qu'en local : en prod, un utilisateur dédié à la passerelle.
    host: str = "localhost"
    port: int = 5672
    username: str = "guest"
    password: SecretStr = SecretStr("guest")
    vhost: str = "/"
    tls: bool = False  # true en prod : connexion chiffrée (amqps, port 5671 en général)
    exchange: str = "llm_gateway.tasks"  # exchange direct ; clé de routage = nom de la tâche
    queue_prefix: str = "llm_gateway.tasks"  # file de requêtes d'un service : "<préfixe>.<tâche>"
    reply_queue_prefix: str = "llm_gateway.results"  # file de réponse d'un service : "<préfixe>.<tâche>"
    connect_timeout_s: float = 5.0


class JobsSettings(BaseModel):
    """Attente des résultats et conservation des jobs, quel que soit le transport (RabbitMQ ou HTTP)."""

    # Attente de la réponse par POST /v1/tasks avant de répondre 202 + job_id, selon la classe de latence
    wait_timeout_realtime_s: float = 30.0
    wait_timeout_async_s: float = 60.0
    # Durée de conservation des résultats en mémoire pour GET /v1/tasks/{job_id}
    results_ttl_s: float = 3600.0


class Settings(BaseSettings):
    """Configuration lue depuis l'environnement ou le fichier .env (ex. JOBS__RESULTS_TTL_S). Variables inconnues
    ignorées : le .env porte aussi celles de l'annuaire (RAG__URL, REPORTING__API_KEY…)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
    )

    external_llm: ExternalLLMSettings = ExternalLLMSettings()
    rabbitmq: RabbitMQSettings = RabbitMQSettings()
    jobs: JobsSettings = JobsSettings()
    services_file: str = "services.yaml"  # SERVICES_FILE : annuaire des services (chemin relatif au dossier courant)
    log_level: str = "INFO"  # LOG_LEVEL : niveau du journal d'audit


@lru_cache
def get_settings() -> Settings:
    return Settings()
