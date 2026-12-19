from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from indexation.worker import RabbitMQSettings


class RetrySettings(BaseModel):
    """Échecs passagers (modèle, stockage ou Qdrant injoignables) : nouvel essai après `delay_s`, `max_attempts`
    tentatives au total, puis réponse `failed` (voir `worker.RetryPolicy`). En HTTP : réponse 503, sans nouvel essai."""

    delay_s: float = Field(default=60.0, gt=0)
    max_attempts: int = Field(default=5, ge=1)


class EmbeddingsSettings(BaseModel):
    """Modèle d'embeddings du service (toujours local : démarrage refusé sinon), pour les extraits et pour les
    questions de la recherche. Le changer impose de tout réindexer (l'index refuse un autre modèle)."""

    base_url: str = "http://localhost:11434/v1"
    model: str = "bge-m3"
    dimension: int = Field(default=1024, gt=0)  # doit correspondre à la collection Qdrant
    timeout_s: float = 60.0
    batch_size: int = Field(default=32, ge=1)  # textes envoyés par appel


class StorageSettings(BaseModel):
    """Stockage privé des fichiers : disque local ou S3 (Garage)."""

    driver: Literal["local", "s3"] = "local"
    local_root: str = "/var/lib/osep/documents"  # driver local : le chemin du document est relatif à ce dossier
    s3_endpoint: str | None = None  # ex. http://garage:3900
    s3_region: str = "garage"
    s3_bucket: str | None = None
    # Dossier ajouté devant le chemin enregistré en base (ex. « private » : l'application range ses fichiers privés
    # sous private/ dans le bucket, mais enregistre `path` sans ce dossier)
    s3_prefix: str = ""
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    max_bytes: int = Field(default=200 * 1024 * 1024, gt=0)  # fichier plus gros : refusé

    @model_validator(mode="after")
    def _s3_complet(self) -> "StorageSettings":
        if self.driver == "s3":
            required = ("s3_endpoint", "s3_bucket", "s3_access_key", "s3_secret_key")
            missing = [n for n in required if not getattr(self, n)]
            if missing:
                raise ValueError(f"STORAGE__DRIVER=s3 mais configuration incomplète : {', '.join(missing)}")
        if ".." in self.s3_prefix.split("/"):
            raise ValueError("STORAGE__S3_PREFIX ne doit pas contenir « .. »")
        return self


class ExtractionSettings(BaseModel):
    ocr_language: str = "fra"  # langue de tesseract (paquet tesseract-ocr-fra dans l'image)
    ocr_dpi: int = Field(default=300, ge=72)  # résolution des pages PDF rendues pour l'OCR
    command_timeout_s: float = Field(default=120.0, gt=0)  # par appel de pdftotext, pdftoppm ou tesseract


class ChunkingSettings(BaseModel):
    """Découpage en extraits (langchain-text-splitters), en caractères : entre `min_size` et `max_size`."""

    min_size: int = Field(default=1200, gt=0)  # un extrait plus court est fusionné avec le suivant si possible
    max_size: int = Field(default=1800, gt=0)
    overlap: int = Field(default=200, ge=0)  # chevauchement entre extraits consécutifs

    @model_validator(mode="after")
    def _coherent(self) -> "ChunkingSettings":
        if not self.overlap < self.min_size <= self.max_size:
            raise ValueError("Il faut CHUNKING__OVERLAP < CHUNKING__MIN_SIZE <= CHUNKING__MAX_SIZE.")
        return self


class QdrantSettings(BaseModel):
    url: str = "http://localhost:6333"
    api_key: SecretStr | None = None  # obligatoire en prod
    collection: str = "documents"
    timeout_s: float = 30.0


class ServerSettings(BaseModel):
    """API HTTP du service : indexation d'un document, recherche dans l'index, santé."""

    host: str = "127.0.0.1"  # 0.0.0.0 en conteneur
    port: int = 8002
    # Jeton (16 caractères au moins) à présenter en `Authorization: Bearer …`, partagé avec le chat RAG (son
    # SEARCH__API_KEY). Vide : authentification désactivée (dev seulement ; obligatoire en prod, l'index contient les
    # textes des documents).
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


class OsepDBSettings(BaseModel):
    """Base MySQL de l'application OSEP, lue en lecture seule (table `document`, utilisateur limité à SELECT), adresse
    privée obligatoire. Paramètres séparés : pas d'URL à encoder."""

    host: str = "localhost"
    port: int = 3306
    username: str = "indexation"
    password: SecretStr = SecretStr("")  # jamais affiché ni journalisé
    database: str = "osep"
    tls: bool = False  # true en prod si la base est sur une autre machine (certificat et nom d'hôte vérifiés)
    connect_timeout_s: float = Field(default=5.0, gt=0)
    query_timeout_s: float = Field(default=10.0, gt=0)  # au-delà : échec passager (nouvel essai, 503 en HTTP)
    pool_size: int = Field(default=2, ge=1)


class Settings(BaseSettings):
    """Configuration lue depuis l'environnement ou le fichier .env (ex. QDRANT__COLLECTION)."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", env_nested_delimiter="__")

    server: ServerSettings
    rabbitmq: RabbitMQSettings = RabbitMQSettings()
    retry: RetrySettings = RetrySettings()
    embeddings: EmbeddingsSettings = EmbeddingsSettings()
    storage: StorageSettings = StorageSettings()
    extraction: ExtractionSettings = ExtractionSettings()
    chunking: ChunkingSettings = ChunkingSettings()
    qdrant: QdrantSettings = QdrantSettings()
    osep_db: OsepDBSettings = OsepDBSettings()
    # Valeurs de document.related_to_object_type (casse ignorée, nom court d'une classe PHP accepté) → type de
    # l'index, en JSON. Un type absent de la table : document refusé (projet ou programme seulement).
    object_types: dict[str, str] = {"project": "project", "program": "program"}
    handler_timeout_s: float = 1800.0  # délai maximal pour un document (OCR compris) ; au-delà, échec définitif
    search_timeout_s: float = 30.0  # délai maximal d'une recherche (embedding de la question compris)
    log_level: str = "INFO"
