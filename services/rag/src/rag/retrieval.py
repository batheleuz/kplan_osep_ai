"""Recherche des passages pertinents par l'API du service d'indexation (`POST /v1/search`), seul propriétaire
de l'index : le chat RAG n'accède ni à Qdrant ni au modèle d'embeddings. La question est envoyée à une adresse
privée seulement (vérifiée au démarrage et avant chaque envoi), avec le jeton partagé (`SEARCH__API_KEY`)."""

import httpx
from pydantic import ValidationError

from rag.execution import HandlerError, invalid_fields
from rag.messages import SearchRequest, SearchResult
from rag.sovereignty import SovereigntyError, assert_local_endpoint


class SearchClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str) -> None:
        """`http` : client sans redirection, avec le jeton et les délais de la configuration `SEARCH__*`."""
        self.http = http
        self.base_url = base_url
        self.url = base_url.rstrip("/") + "/v1/search"

    async def search(self, request: SearchRequest) -> SearchResult:
        """Lève HandlerError si la recherche échoue (le message n'expose jamais la question ni la réponse reçue)."""
        try:
            assert_local_endpoint(self.base_url)
        except SovereigntyError as e:
            raise HandlerError(f"Service de recherche refusé : {e}") from e
        try:
            response = await self.http.post(
                self.url, content=request.model_dump_json(), headers={"Content-Type": "application/json"}
            )
        except httpx.TimeoutException as e:
            raise HandlerError("Le service de recherche n'a pas répondu à temps.") from e
        except httpx.HTTPError as e:
            raise HandlerError("Service de recherche injoignable.") from e
        if response.status_code in (500, 503):
            # Message du service de recherche (jamais la question) : index refusé, modèle ou Qdrant injoignable…
            detail = _detail(response)
            raise HandlerError(f"Recherche impossible : {detail}" if detail else "Recherche impossible.")
        if response.status_code != 200:
            raise HandlerError(f"Le service de recherche a répondu HTTP {response.status_code}.")
        try:
            return SearchResult.model_validate_json(response.content)
        except ValidationError as e:
            raise HandlerError(f"Réponse de la recherche non conforme (champs : {invalid_fields(e)}).") from e


def _detail(response: httpx.Response) -> str | None:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return None
    return detail[:300] if isinstance(detail, str) else None
