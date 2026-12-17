"""Appel du LLM de rédaction (API compatible OpenAI), avec relances et cache en mémoire."""

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from typing import Literal

import httpx
import openai

from reporting.config import CacheSettings, LLMSettings
from reporting.rendering import clean_text
from reporting.sovereignty import SovereigntyError, assert_local_endpoint

logger = logging.getLogger(__name__)

Effort = Literal["medium", "low"]


class LLMError(RuntimeError):
    """Échec de la rédaction après les relances (message technique : pour les journaux seulement)."""


class TextCache:
    """Cache LRU à durée de vie : le seul état du service, perdu au redémarrage."""

    def __init__(self, settings: CacheSettings) -> None:
        self.ttl_s = settings.ttl_s
        self.max_entries = settings.max_entries
        self._entries: OrderedDict[str, tuple[float, str, str]] = OrderedDict()

    def get(self, key: str) -> tuple[str, str] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, text, model = entry
        if time.monotonic() >= expires:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return text, model

    def put(self, key: str, text: str, model: str) -> None:
        if self.ttl_s <= 0:
            return
        self._entries[key] = (time.monotonic() + self.ttl_s, text, model)
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)


class Writer:
    def __init__(
        self, settings: LLMSettings, cache: CacheSettings, http_client: httpx.AsyncClient | None = None
    ) -> None:
        self.settings = settings
        self.cache = TextCache(cache)
        self.client = openai.AsyncOpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key.get_secret_value() if settings.api_key else "sans-cle",
            timeout=settings.timeout_s,
            max_retries=settings.max_retries,
            # Aucune redirection suivie : les données ne peuvent pas être renvoyées ailleurs
            http_client=http_client or openai.DefaultAsyncHttpxClient(follow_redirects=False),
        )

    async def close(self) -> None:
        await self.client.close()

    async def write(self, system: str, user: str, effort: Effort) -> tuple[str, str]:
        """Texte rédigé (nettoyé, non vide) et modèle utilisé. Lève LLMError."""
        s = self.settings
        reasoning = s.effort_medium if effort == "medium" else s.effort_low
        key = hashlib.sha256("\0".join([s.model, reasoning or "", system, user]).encode()).hexdigest()
        if (cached := self.cache.get(key)) is not None:
            logger.info("Rédaction servie par le cache (modèle %s)", cached[1])
            return cached
        try:
            await asyncio.to_thread(assert_local_endpoint, s.base_url)  # revérifiée avant chaque envoi
        except SovereigntyError as e:
            raise LLMError(str(e)) from e
        try:
            response = await self.client.chat.completions.create(
                model=s.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=s.temperature,
                max_tokens=s.max_tokens,
                **({"reasoning_effort": reasoning} if reasoning else {}),
            )
        except openai.APIStatusError as e:
            # Pas le corps de la réponse dans les journaux : il peut citer le prompt
            raise LLMError(f"{type(e).__name__} (HTTP {e.status_code})") from e
        except openai.OpenAIError as e:
            raise LLMError(type(e).__name__) from e
        choice = response.choices[0] if response.choices else None
        text = clean_text(choice.message.content if choice else None)
        if not text:
            raise LLMError("réponse vide du LLM")
        if choice.finish_reason == "length":
            logger.warning("Réponse du LLM tronquée (LLM__MAX_TOKENS atteint)")
        model = response.model or s.model
        self.cache.put(key, text, model)
        return text, model
