"""Règles de mise en forme des données envoyées au LLM (il recopie ce qu'il reçoit : ces règles garantissent la
cohérence des textes produits) et des libellés des points d'attention."""

import html
import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from reporting.config import AmountSettings

NBSP = " "  # espace insécable avant « % »
DESCRIPTION_MAX_CHARS = 1500


def _round(value: float, digits: int) -> Decimal:
    """Arrondi commercial (0,5 → au-dessus), et non l'arrondi bancaire de `round()`."""
    return Decimal(str(value)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def format_number(value: float, digits: int = 0) -> str:
    """Nombre à la française : espace entre les milliers, virgule décimale (`1 234,5`)."""
    rounded = _round(value, digits)
    sign = "-" if rounded < 0 else ""
    rounded = abs(rounded)
    text = f"{int(rounded):,}".replace(",", " ")
    if digits:
        text += "," + f"{rounded:.{digits}f}".split(".")[1]
    return sign + text


def currency_label(code: str) -> str:
    """`XOF` s'affiche « F CFA » ; les autres codes tels quels."""
    code = code.strip()
    return "F CFA" if code.upper() == "XOF" else code


def format_amount(value: float, currency: str, thresholds: AmountSettings) -> str:
    """Forme complète, puis forme abrégée entre parenthèses au-delà des seuils :
    `9 000 000 000 F CFA (9,0 Md F CFA)`, `400 000 000 F CFA (400,0 M F CFA)`, `250 000 F CFA`."""
    unit = currency_label(currency)
    full = f"{format_number(value, 0 if float(value).is_integer() else 2)} {unit}"
    if abs(value) >= thresholds.billion:
        return f"{full} ({format_number(value / thresholds.billion, 1)} Md {unit})"
    if abs(value) >= thresholds.million:
        return f"{full} ({format_number(value / thresholds.million, 1)} M {unit})"
    return full


def format_percent(value: float) -> str:
    """Une décimale : `84,5 %` (espace insécable)."""
    return f"{format_number(value, 1)}{NBSP}%"


def format_percent_int(value: float) -> str:
    """Arrondi à l'entier, pour les libellés des points d'attention : `40 %`."""
    return f"{format_number(value, 0)}{NBSP}%"


def format_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


_SCRIPTS = re.compile(r"<\s*(script|style)\b[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)
_BREAKS = re.compile(r"<\s*br\s*/?\s*>|<\s*/\s*(?:p|li|div|h[1-6])\s*>", re.I)
_TAGS = re.compile(r"<[^>]*>")
_SPACES = re.compile(r"[^\S\n]+")  # blancs, sauf le saut de ligne (espace insécable compris)


def clean_description(text: str | None, limit: int = DESCRIPTION_MAX_CHARS) -> str | None:
    """Texte brut : HTML retiré (fins de paragraphe, d'élément de liste, de bloc et de titre, et `<br>` deviennent des
    sauts de ligne), entités décodées, espaces réduits, tronqué à `limit` caractères (« … » compris)."""
    if not text:
        return None
    text = _BREAKS.sub("\n", _SCRIPTS.sub("", text))
    text = html.unescape(_TAGS.sub("", text))
    lines = [_SPACES.sub(" ", line).strip() for line in text.replace("\r", "\n").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or None
