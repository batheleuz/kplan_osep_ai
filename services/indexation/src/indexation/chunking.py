"""Découpage du texte extrait en extraits de `min_size` à `max_size` caractères, en gardant les numéros de page.

Les pages sont mises bout à bout ; `RecursiveCharacterTextSplitter` (langchain-text-splitters) coupe d'abord sur les
paragraphes, puis les lignes, les phrases, les mots, en extraits d'au plus `max_size` caractères qui se chevauchent
de `overlap` caractères. Un extrait plus court que `min_size` est ensuite fusionné avec le suivant tant que le
résultat ne dépasse pas `max_size`. Chaque extrait garde la première et la dernière page qu'il couvre.
"""

from bisect import bisect_right
from dataclasses import dataclass

from langchain_text_splitters import RecursiveCharacterTextSplitter

from indexation.config import ChunkingSettings
from indexation.extraction import Page

PAGE_SEPARATOR = "\n\n"


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    text: str
    page_start: int | None
    page_end: int | None


class TextChunker:
    def __init__(self, settings: ChunkingSettings) -> None:
        self.min_size = settings.min_size
        self.max_size = settings.max_size
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=settings.max_size,
            chunk_overlap=settings.overlap,
            separators=["\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", ""],
            keep_separator="end",
            add_start_index=True,  # position de chaque extrait dans le texte complet : sert à retrouver ses pages
        )

    def split(self, pages: list[Page]) -> list[Chunk]:
        full, starts, numbers = "", [], []
        for page in pages:
            if full:
                full += PAGE_SEPARATOR
            starts.append(len(full))
            numbers.append(page.number)
            full += page.text
        if not full:
            return []

        spans = [(d.metadata["start_index"], d.metadata["start_index"] + len(d.page_content))
                 for d in self.splitter.create_documents([full])]
        merged: list[tuple[int, int]] = []
        for start, end in spans:
            if merged:
                prev_start, prev_end = merged[-1]
                if prev_end - prev_start < self.min_size and end - prev_start <= self.max_size:
                    merged[-1] = (prev_start, max(prev_end, end))  # trop court : fusionné avec le suivant
                    continue
            merged.append((start, end))

        def page_at(offset: int) -> int | None:
            return numbers[bisect_right(starts, offset) - 1]

        return [
            Chunk(i, full[start:end].strip(), page_at(start), page_at(end - 1))
            for i, (start, end) in enumerate(merged)
        ]
