"""Calcul des embeddings avec le modèle local du service (`EMBEDDINGS__*`, API compatible OpenAI : Ollama, vLLM…).

Utilisé pour les extraits (pipeline d'indexation) et pour les questions (API de recherche) : les deux sont encodés
par ce même module et ce même modèle, sinon les vecteurs ne seraient pas comparables. Le client httpx doit être créé
avec `follow_redirects=False`.
"""

import httpx

from indexation.config import EmbeddingsSettings
from indexation.errors import HandlerError, TransientError
from indexation.sovereignty import SovereigntyError, assert_local_endpoint


async def embed(client: httpx.AsyncClient, settings: EmbeddingsSettings, texts: list[str]) -> list[list[float]]:
    """Renvoie un vecteur par texte, dans l'ordre. Lève TransientError si le serveur est injoignable, trop lent ou
    surchargé (un nouvel essai peut réussir), HandlerError pour les autres échecs."""
    # Défense en profondeur : vérifié au démarrage du service, et de nouveau avant d'envoyer un texte
    try:
        assert_local_endpoint(settings.base_url)
    except SovereigntyError as e:
        raise HandlerError(f"Modèle d'embeddings refusé : {e}") from e

    url = settings.base_url.rstrip("/") + "/embeddings"
    vectors: list[list[float]] = []
    for i in range(0, len(texts), settings.batch_size):
        batch = texts[i : i + settings.batch_size]
        try:
            response = await client.post(
                url, json={"model": settings.model, "input": batch}, timeout=settings.timeout_s
            )
        except httpx.TimeoutException as e:
            raise TransientError("Le serveur d'embeddings n'a pas répondu à temps.") from e
        except httpx.TransportError as e:
            raise TransientError("Serveur d'embeddings injoignable.") from e
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientError(f"Serveur d'embeddings indisponible ({response.status_code}).")
        if response.status_code != 200:
            raise HandlerError(f"Erreur du serveur d'embeddings ({response.status_code}).")

        data = sorted(response.json()["data"], key=lambda d: d["index"])  # ordre garanti par l'index
        batch_vectors = [d["embedding"] for d in data]
        if len(batch_vectors) != len(batch) or any(len(v) != settings.dimension for v in batch_vectors):
            got = sorted({len(v) for v in batch_vectors})
            raise HandlerError(
                f"Embeddings non conformes : dimension {got} reçue, {settings.dimension} attendue "
                f"(modèle {settings.model})."
            )
        vectors.extend(batch_vectors)
    return vectors
