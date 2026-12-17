"""Configuration par variables d'environnement (pydantic-settings) : sections `SECTION__CHAMP`, plus `LLM_PERSONA`,
`STATUS_LABELS`, `DEFAULT_CURRENCY`, `MAX_POINTS`, `TOTAL_TIMEOUT_S` et `LOG_LEVEL`."""

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_PERSONA = (
    "Tu es l'assistant IA d'OSEP, la plateforme de suivi-évaluation des projets du ministère de la Communication, des "
    "Télécommunications et du Numérique (MCTN) du Sénégal. Tes lecteurs sont des agents de l'État : chefs de projet, "
    "chargés de suivi-évaluation, directeurs."
)


def _empty_to_none(value: object) -> object:
    return None if value is None or (isinstance(value, str) and not value.strip()) else value


class ServerSettings(BaseModel):
    """API HTTP du service."""

    host: str = "127.0.0.1"  # 0.0.0.0 en conteneur
    port: int = 8003
    # Clé à présenter en `Authorization: Bearer …` (16 caractères au moins). Vide : authentification désactivée (dev
    # seulement ; obligatoire en prod).
    api_key: SecretStr | None = None

    @field_validator("api_key", mode="before")
    @classmethod
    def _vide(cls, value: object) -> object:
        return _empty_to_none(value)

    @field_validator("api_key")
    @classmethod
    def _longueur(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 16:
            raise ValueError("jeton trop court (16 caractères au moins)")
        return value


class OsepDBSettings(BaseModel):
    """Base MySQL de l'application OSEP, lue en lecture seule (utilisateur limité à SELECT), adresse privée
    obligatoire. Paramètres séparés : pas d'URL à encoder."""

    host: str = "localhost"
    port: int = 3306
    username: str = "reporting"
    password: SecretStr = SecretStr("")  # jamais affiché ni journalisé
    database: str = "osep"
    tls: bool = False  # true en prod si la base est sur une autre machine (certificat et nom d'hôte vérifiés)
    connect_timeout_s: float = Field(default=5.0, gt=0)
    query_timeout_s: float = Field(default=10.0, gt=0)  # durée maximale d'une lecture complète (503 au-delà)
    pool_size: int = Field(default=5, ge=1)


class LLMSettings(BaseModel):
    """LLM de rédaction (API compatible OpenAI : Ollama en dev, vLLM en prod), adresse privée obligatoire."""

    base_url: str = "http://localhost:11434/v1"
    model: str = "qwen3.5:2b"
    api_key: SecretStr | None = None  # si le serveur en exige une (vLLM avec --api-key)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=1500, gt=0)
    timeout_s: float = Field(default=120.0, gt=0)  # par tentative
    max_retries: int = Field(default=2, ge=0)  # relances du client (erreurs de connexion, 408, 429, 5xx)
    # Valeur envoyée en `reasoning_effort` pour l'effort « moyen » (rapports) et « faible » (synthèse des points
    # d'attention). Vide : paramètre non envoyé (modèle sans raisonnement). « none » désactive le raisonnement
    # (utile sur CPU).
    effort_medium: str | None = "medium"
    effort_low: str | None = "low"

    @field_validator("api_key", "effort_medium", "effort_low", mode="before")
    @classmethod
    def _vides(cls, value: object) -> object:
        return _empty_to_none(value)


class AttentionSettings(BaseModel):
    """Seuils des règles des points d'attention (à valider avec le métier)."""

    overdue_progress: float = 99.5  # échéance dépassée si l'avancement est inférieur
    behind_gap: float = 20.0  # écart minimal (points) entre temps écoulé et avancement
    underspend_gap: float = 30.0  # écart minimal (points) entre temps écoulé et décaissement
    overcommit_factor: float = 1.001  # sur-engagement si engagé > alloué × ce facteur


class AmountSettings(BaseModel):
    """Seuils de la forme abrégée des montants (à valider avec le métier)."""

    billion: float = Field(default=1e9, gt=0)  # « Md » à partir de
    million: float = Field(default=1e6, gt=0)  # « M » à partir de


class CacheSettings(BaseModel):
    """Cache en mémoire des textes rédigés (même modèle, même prompt : même texte). Seule mémoire du service."""

    ttl_s: float = Field(default=3600.0, ge=0)  # 0 : cache désactivé
    max_entries: int = Field(default=256, ge=1)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", env_nested_delimiter="__", extra="ignore"
    )

    server: ServerSettings = ServerSettings()
    osep_db: OsepDBSettings = OsepDBSettings()
    llm: LLMSettings = LLMSettings()
    attention: AttentionSettings = AttentionSettings()
    amounts: AmountSettings = AmountSettings()
    cache: CacheSettings = CacheSettings()
    llm_persona: str = DEFAULT_PERSONA
    # Libellés affichés des statuts (project.status, component.status), en JSON : {"in_progress": "En cours"}. Un
    # statut absent de la table est transmis tel qu'il est en base.
    status_labels: dict[str, str] = {}
    default_currency: str = "XOF"  # si ni le projet ni son programme n'ont de devise
    max_points: int = Field(default=30, ge=1)  # points détaillés envoyés au LLM (synthèse des points d'attention)
    total_timeout_s: float = Field(default=300.0, gt=0)  # délai total d'une rédaction, relances comprises (504 sinon)
    log_level: str = "INFO"

    @field_validator("llm_persona", mode="before")
    @classmethod
    def _persona(cls, value: object) -> object:
        return DEFAULT_PERSONA if _empty_to_none(value) is None else value
