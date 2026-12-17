"""Sortie du LLM : Markdown converti en HTML sûr (liste blanche), le HTML brut écrit par le modèle étant retiré."""

import html
import re

import nh3
from markdown_it import MarkdownIt

ALLOWED_TAGS = {"p", "br", "strong", "em", "ul", "ol", "li", "h4"}

# HTML brut activé côté Markdown pour que nh3 le voie comme des balises et le retire (au lieu de l'afficher
# échappé) ; le contenu de <script> et <style> est supprimé.
_markdown = MarkdownIt("commonmark", {"html": True})
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.M)


def clean_text(text: str | None) -> str:
    """Texte du modèle : raisonnement éventuel (`<think>…</think>`) retiré, espaces de fin de ligne et lignes vides
    en trop supprimés."""
    text = _THINK.sub("", text or "")
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def to_safe_html(markdown: str) -> str:
    return nh3.clean(_markdown.render(markdown), tags=ALLOWED_TAGS, attributes={}, link_rel=None).strip()


def narrative_html(markdown: str) -> str:
    """Rapport narratif : découpé sur les lignes de titre ; chaque titre devient un `<h4>` échappé, chaque corps de
    section passe par la conversion sûre."""
    parts: list[str] = []

    def section(title: str | None, body: str) -> None:
        if title:
            parts.append(f"<h4>{html.escape(title.strip('*_ '), quote=False)}</h4>")
        if body.strip():
            parts.append(to_safe_html(body))

    title, position = None, 0
    for match in _HEADING.finditer(markdown):
        section(title, markdown[position : match.start()])
        title, position = match.group(1), match.end()
    section(title, markdown[position:])
    return "\n".join(parts)
