from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from rag.database import MySQLSettings
from rag.generation import LLMBlock
from rag.messages import Backend


class ServerSettings(BaseModel):
    """API HTTP du service, appelée par la passerelle ou directement (tests du service seul)."""

    host: str = "127.0.0.1"  # 0.0.0.0 en conteneur
    port: int = 8001
    # Jeton (16 caractères au moins) à présenter en `Authorization: Bearer …`, partagé avec la passerelle (son
    # RAG__API_KEY). Vide : authentification désactivée (dev seulement ; obligatoire en prod, sinon n'importe qui sur
    # le réseau pourrait interroger les documents et les conversations).
    api_key: SecretStr | None = None

    @field_validator("api_key", mode="before")
    @classmethod
    def _vide_absent(cls, value: object) -> object:
        return None if value is None or (isinstance(value, str) and not value.strip()) else value

    @field_validator("api_key")
    @classmethod
    def _longueur(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 16:
            raise ValueError("jeton trop court (16 caractères au moins)")
        return value


class LocalLLMSettings(BaseModel):
    """LLM interne (souverain) : reformulation des questions, génération par défaut et repli de l'externe."""

    base_url: str = "http://localhost:11434/v1"  # adresse privée obligatoire (démarrage refusé sinon)
    model: str = "qwen3.5:2b"
    max_tokens: int = 512
    temperature: float = 0.0
    timeout_s: float = 60.0
    reasoning_effort: str | None = "none"  # désactive le mode thinking (indispensable sur CPU) ; vide : rien envoyé

    def block(self) -> LLMBlock:
        return LLMBlock(
            backend=Backend.LOCAL, base_url=self.base_url, model=self.model, max_tokens=self.max_tokens,
            temperature=self.temperature, timeout_s=self.timeout_s, reasoning_effort=self.reasoning_effort,
        )


class ExternalLLMSettings(BaseModel):
    """LLM externe, utilisé seulement quand la passerelle le permet (`external_allowed`) ET qu'il est configuré
    (`base_url` et `model`) ; sinon le service reste sur l'interne."""

    base_url: str | None = None
    model: str | None = None
    api_key: SecretStr | None = None
    max_tokens: int = 1024
    temperature: float = 0.0
    timeout_s: float = 15.0

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    def block(self) -> LLMBlock:
        return LLMBlock(
            backend=Backend.EXTERNAL, base_url=self.base_url, model=self.model, max_tokens=self.max_tokens,
            temperature=self.temperature, timeout_s=self.timeout_s,
        )


class SearchSettings(BaseModel):
    """API de recherche du service d'indexation (`POST /v1/search`), seul propriétaire de l'index."""

    url: str = "http://localhost:8002"  # adresse privée obligatoire (démarrage refusé sinon) : reçoit les questions
    api_key: SecretStr | None = None  # jeton du service d'indexation (son SERVER__API_KEY) ; vide : aucun en-tête
    connect_timeout_s: float = 5.0
    timeout_s: float = 60.0  # durée maximale d'une recherche (embedding de la question compris)

    @field_validator("api_key", mode="before")
    @classmethod
    def _vide_absent(cls, value: object) -> object:
        return None if value is None or (isinstance(value, str) and not value.strip()) else value

    @field_validator("api_key")
    @classmethod
    def _longueur(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 16:
            raise ValueError("jeton trop court (16 caractères au moins)")
        return value


class RetrievalSettings(BaseModel):
    top_k: int = Field(default=4, ge=1, le=50)  # passages fournis au modèle
    score_threshold: float | None = None  # score cosinus minimal (aucun seuil par défaut)
    # Reformulation de la question avec l'historique avant la recherche : derniers échanges pris en compte
    # (0 : désactivée)
    rewrite_history_turns: int = Field(default=6, ge=0)
    rewrite_max_tokens: int = Field(default=128, ge=16)


class ConversationSettings(BaseModel):
    history_turns: int = Field(default=10, ge=0)  # derniers échanges de la conversation fournis à la génération


class Settings(BaseSettings):
    """Configuration lue depuis l'environnement ou le fichier .env (ex. LOCAL_LLM__MODEL)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", env_nested_delimiter="__")

    server: ServerSettings
    local_llm: LocalLLMSettings = LocalLLMSettings()
    external_llm: ExternalLLMSettings = ExternalLLMSettings()
    search: SearchSettings
    # Schéma MySQL du service : conversations (tables chat_conversation et chat_message)
    mysql: MySQLSettings = MySQLSettings()
    retrieval: RetrievalSettings = RetrievalSettings()
    conversation: ConversationSettings = ConversationSettings()
    handler_timeout_s: float = 300.0  # délai maximal d'une réponse (reformulation, recherche, génération, repli)
    log_level: str = "INFO"
