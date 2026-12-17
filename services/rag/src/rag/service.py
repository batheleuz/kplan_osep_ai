"""Traitement d'un message du chat RAG : conversation, reformulation, recherche dans les documents du projet ou du
programme, génération (LLM interne, ou externe si la passerelle le permet), enregistrement de l'échange."""

import logging
import re
import time
from typing import Annotated, Any, Literal

from pydantic import BaseModel, StringConstraints, ValidationError, field_validator

from rag.config import Settings
from rag.conversations import ConversationStore
from rag.execution import HandlerError, HandlerResult, invalid_fields
from rag.generation import LLMBlock, build_messages, generate, rewrite_question
from rag.messages import Backend, Passage, SearchRequest, ServiceRequest
from rag.retrieval import SearchClient

logger = logging.getLogger(__name__)

NO_PASSAGE_ANSWER = "Je n'ai trouvé aucun passage pertinent dans les documents indexés pour répondre à cette question."

CITATION = re.compile(r"\s?\[(\d+)\]")


def drop_invalid_citations(answer: str, count: int) -> str:
    """Retire les citations `[n]` qui ne renvoient à aucune source (un petit modèle recopie parfois les numéros des
    réponses précédentes de l'historique)."""
    return CITATION.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= count else "", answer)


class ChatRequest(BaseModel):
    """`payload` du chat RAG : la question porte sur les documents rattachés à un projet ou à un programme."""

    scope: Literal["project", "program"]
    scope_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]

    @field_validator("scope", mode="before")
    @classmethod
    def _minuscules(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value  # « Project » accepté

    @field_validator("scope_id", mode="before")
    @classmethod
    def _entier_accepte(cls, value: Any) -> Any:
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


class RagService:
    def __init__(self, settings: Settings, search: SearchClient, conversations: ConversationStore) -> None:
        self.settings = settings
        self.search = search
        self.conversations = conversations
        self.local = settings.local_llm.block()
        self.external = settings.external_llm.block() if settings.external_llm.configured else None
        key = settings.external_llm.api_key
        self._external_api_key = key.get_secret_value() if key else None

    async def handle(self, msg: ServiceRequest) -> HandlerResult:
        try:
            request = ChatRequest.model_validate(msg.payload)
        except ValidationError as e:
            raise HandlerError(f"Message invalide (champs : {invalid_fields(e)}).") from e
        conversation_id = await self.conversations.current(msg.user_id, request.scope, request.scope_id)
        history = await self.conversations.history(conversation_id, self.settings.conversation.history_turns)

        r = self.settings.retrieval
        query = await self._retrieval_query(msg, request.message, history)
        found = await self.search.search(
            SearchRequest(query=query, scope=request.scope, scope_id=request.scope_id, top_k=r.top_k,
                          score_threshold=r.score_threshold)
        )
        passages, embedding_model = list(found.passages), found.embedding_model
        if not passages:
            # Rien à fournir au modèle : réponse directe, sans appel (évite une réponse inventée)
            logger.info("Job %s : aucun passage pertinent, pas de génération", msg.job_id)
            return await self._finish(
                conversation_id, request, NO_PASSAGE_ANSWER, [], query, embedding_model, None, False
            )
        messages = build_messages(request.message, history, passages)

        # Externe seulement si la passerelle le permet et qu'il est configuré ; repli sur l'interne, jamais l'inverse
        use_external = msg.external_allowed and self.external is not None
        if msg.external_allowed and self.external is None:
            logger.info("Job %s : externe permis mais non configuré, génération interne", msg.job_id)
        block, fallback_used = (self.external if use_external else self.local), False
        try:
            answer = await generate(block, messages, self._external_api_key)
        except HandlerError as e:
            if block.backend != Backend.EXTERNAL:
                raise
            logger.warning("Job %s : échec du modèle externe (%s), repli sur %s", msg.job_id, e, self.local.model)
            block, fallback_used = self.local, True
            answer = await generate(block, messages, self._external_api_key)
        answer = drop_invalid_citations(answer, len(passages))

        # Jamais la question ni la réponse dans les logs
        logger.info(
            "Job %s : conversation %s, %d passage(s), génération %s (%s)%s",
            msg.job_id, conversation_id, len(passages), block.model, block.backend,
            ", après repli" if fallback_used else "",
        )
        return await self._finish(
            conversation_id, request, answer, passages, query, embedding_model, block, fallback_used
        )

    async def _retrieval_query(self, msg: ServiceRequest, question: str, history: list[tuple[str, str]]) -> str:
        """Question utilisée pour la recherche : reformulée avec l'historique pour être compréhensible seule
        (« Et sa durée ? » → « Quelle est la durée du contrat de maintenance ? »). Toujours avec le LLM interne
        (l'historique contient des extraits documentaires). En cas d'échec, on cherche avec la question telle quelle."""
        turns = self.settings.retrieval.rewrite_history_turns
        if not history or turns == 0:
            return question
        start = time.perf_counter()
        try:
            query = await rewrite_question(
                self.local, history[-turns * 2 :], question, self.settings.retrieval.rewrite_max_tokens
            )
        except HandlerError as e:
            logger.warning(
                "Job %s : reformulation impossible (%s), recherche avec la question d'origine", msg.job_id, e
            )
            return question
        logger.info("Job %s : question reformulée par %s en %d ms", msg.job_id, self.local.model,
                    int((time.perf_counter() - start) * 1000))
        return query

    async def _finish(
        self,
        conversation_id: str,
        request: ChatRequest,
        answer: str,
        passages: list[Passage],
        query: str,
        embedding_model: str,
        block: LLMBlock | None,
        fallback_used: bool,
    ) -> HandlerResult:
        sources = [
            {"n": i, "document_id": p.document_id, "title": p.title, "page_start": p.page_start,
             "page_end": p.page_end, "chunk_index": p.chunk_index, "score": round(p.score, 4)}
            for i, p in enumerate(passages, 1)
        ]
        await self.conversations.append_exchange(
            conversation_id, request.message, answer, sources, block.model if block else None
        )
        return HandlerResult(
            {
                "conversation_id": conversation_id,
                "answer": answer,
                "sources": sources,
                "retrieval_query": query,  # question réellement cherchée (reformulée si historique)
                "generation_model": block.model if block else None,  # None : aucune génération
                "embedding_model": embedding_model,  # modèle de l'index (service d'indexation)
            },
            backend=block.backend if block else None,
            model=block.model if block else None,
            fallback_used=fallback_used,
        )
