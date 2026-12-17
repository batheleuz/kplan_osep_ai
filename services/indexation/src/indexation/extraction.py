"""Extraction du texte d'un fichier, page par page quand le format a des pages.

- PDF : `pdftotext` (poppler) ; une page sans texte passe à l'OCR (`pdftoppm` puis `tesseract -l fra`).
- Images : OCR (`tesseract`) ; une image TIFF de plusieurs pages donne plusieurs pages.
- docx (paragraphes et tableaux, dans l'ordre), pptx (une page par diapositive), xlsx / xls (une page par feuille),
  csv, txt, md.

Les outils externes sont lancés sans shell, avec un délai maximal. Les bibliothèques Python (bloquantes) tournent
dans un thread.
"""

import asyncio
import csv
import io
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from indexation.config import ExtractionSettings
from indexation.errors import HandlerError

logger = logging.getLogger(__name__)

TOOLS = ("pdftotext", "pdftoppm", "tesseract")

PDF = "pdf"
IMAGE = "image"
DOCX = "docx"
PPTX = "pptx"
XLSX = "xlsx"
XLS = "xls"
CSV = "csv"
TEXT = "text"

MIME_TYPES = {
    "application/pdf": PDF,
    "image/png": IMAGE,
    "image/jpeg": IMAGE,
    "image/tiff": IMAGE,
    "image/bmp": IMAGE,
    "image/webp": IMAGE,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DOCX,
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": PPTX,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": XLSX,
    "application/vnd.ms-excel": XLS,
    "text/csv": CSV,
    "application/csv": CSV,
    "text/plain": TEXT,
    "text/markdown": TEXT,
    "text/x-markdown": TEXT,
}
EXTENSIONS = {
    ".pdf": PDF, ".png": IMAGE, ".jpg": IMAGE, ".jpeg": IMAGE, ".tif": IMAGE, ".tiff": IMAGE, ".bmp": IMAGE,
    ".webp": IMAGE, ".docx": DOCX, ".pptx": PPTX, ".xlsx": XLSX, ".xls": XLS, ".csv": CSV, ".txt": TEXT, ".md": TEXT,
}


@dataclass(frozen=True, slots=True)
class Page:
    number: int | None  # numéro de page, de diapositive ou de feuille ; None si le format n'a pas de pages
    text: str
    ocr: bool = False


def missing_tools() -> list[str]:
    return [t for t in TOOLS if shutil.which(t) is None]


def detect_format(mime_type: str | None, filename: str) -> str:
    """Format d'après le type MIME enregistré, sinon d'après l'extension. Lève HandlerError s'il n'est pas pris en
    charge."""
    kind = MIME_TYPES.get((mime_type or "").split(";")[0].strip().lower())
    if kind is None:
        kind = EXTENSIONS.get(Path(filename).suffix.lower())
    if kind is None:
        raise HandlerError(f"Format non pris en charge ({mime_type or 'type inconnu'}).")
    return kind


def clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t ]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _table_text(rows) -> str:
    """Une ligne par rangée, cellules séparées par « | », cellules vides ignorées."""
    lines = []
    for row in rows:
        cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
        if cells:
            lines.append(" | ".join(cells))
    return "\n".join(lines)


class TextExtractor:
    def __init__(self, settings: ExtractionSettings) -> None:
        self.settings = settings

    async def extract(self, path: Path, kind: str) -> list[Page]:
        if kind == PDF:
            pages = await self._pdf(path)
        elif kind == IMAGE:
            pages = await self._image(path)
        else:
            parser = {DOCX: _docx, PPTX: _pptx, XLSX: _xlsx, XLS: _xls, CSV: _csv, TEXT: _text}[kind]
            try:
                pages = await asyncio.to_thread(parser, path)
            except HandlerError:
                raise
            except Exception as e:  # fichier corrompu ou mal nommé
                raise HandlerError(f"Fichier illisible ({kind}).") from e
        return [Page(p.number, t, p.ocr) for p in pages if (t := clean(p.text))]

    # --- Outils externes -------------------------------------------------------------------------

    async def _run(self, *args: str) -> bytes:
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        except FileNotFoundError as e:
            raise HandlerError(f"Outil d'extraction absent : {args[0]}.") from e
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self.settings.command_timeout_s)
        except TimeoutError as e:
            process.kill()
            await process.wait()
            raise HandlerError(f"Extraction trop longue ({args[0]}).") from e
        if process.returncode != 0:
            # stderr peut citer le fichier, jamais son contenu : seulement en DEBUG
            logger.debug("%s a échoué (%d) : %s", args[0], process.returncode, stderr[:500])
            raise HandlerError(f"Fichier illisible ({args[0]} a échoué).")
        return stdout

    async def _ocr(self, image: Path) -> str:
        return decode(await self._run("tesseract", str(image), "stdout", "-l", self.settings.ocr_language))

    async def _pdf(self, path: Path) -> list[Page]:
        raw = decode(await self._run("pdftotext", "-enc", "UTF-8", "-eol", "unix", str(path), "-"))
        texts = raw.split("\f")  # pdftotext sépare les pages par un saut de page
        if texts and not texts[-1].strip():
            texts.pop()
        pages = []
        for number, text in enumerate(texts, 1):
            if text.strip():
                pages.append(Page(number, text))
                continue
            # Page sans texte (scannée) : rendue en image puis OCR
            prefix = path.with_name(f"page-{number}")
            await self._run(
                "pdftoppm", "-f", str(number), "-l", str(number), "-r", str(self.settings.ocr_dpi),
                "-png", "-singlefile", str(path), str(prefix),
            )
            image = prefix.with_suffix(".png")
            try:
                pages.append(Page(number, await self._ocr(image), ocr=True))
            finally:
                image.unlink(missing_ok=True)
        return pages

    async def _image(self, path: Path) -> list[Page]:
        texts = (await self._ocr(path)).split("\f")  # une page par image d'un TIFF multipage
        if len(texts) > 1 and not texts[-1].strip():
            texts.pop()
        if len(texts) == 1:
            return [Page(None, texts[0], ocr=True)]
        return [Page(n, t, ocr=True) for n, t in enumerate(texts, 1)]


# --- Formats lus par des bibliothèques Python (exécutés dans un thread) ------------------------------


def _docx(path: Path) -> list[Page]:
    from docx import Document
    from docx.table import Table

    blocks = []
    for item in Document(str(path)).iter_inner_content():  # paragraphes et tableaux dans l'ordre du document
        if isinstance(item, Table):
            blocks.append(_table_text([cell.text for cell in row.cells] for row in item.rows))
        else:
            blocks.append(item.text)
    return [Page(None, "\n".join(blocks))]


def _pptx(path: Path) -> list[Page]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def shape_texts(shapes):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                yield from shape_texts(shape.shapes)
            elif shape.has_text_frame:
                yield shape.text_frame.text
            elif getattr(shape, "has_table", False) and shape.has_table:
                yield _table_text([cell.text for cell in row.cells] for row in shape.table.rows)

    return [
        Page(number, "\n".join(shape_texts(slide.shapes)))
        for number, slide in enumerate(Presentation(str(path)).slides, 1)
    ]


def _xlsx(path: Path) -> list[Page]:
    from openpyxl import load_workbook

    workbook = load_workbook(str(path), read_only=True, data_only=True)
    try:
        return [
            Page(number, f"Feuille : {sheet.title}\n" + _table_text(sheet.iter_rows(values_only=True)))
            for number, sheet in enumerate(workbook.worksheets, 1)
        ]
    finally:
        workbook.close()


def _xls(path: Path) -> list[Page]:
    import xlrd

    workbook = xlrd.open_workbook(str(path), on_demand=True)
    try:
        pages = []
        for number in range(workbook.nsheets):
            sheet = workbook.sheet_by_index(number)
            rows = (sheet.row_values(r) for r in range(sheet.nrows))
            pages.append(Page(number + 1, f"Feuille : {sheet.name}\n" + _table_text(rows)))
        return pages
    finally:
        workbook.release_resources()


def _csv(path: Path) -> list[Page]:
    text = decode(path.read_bytes())
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [Page(None, _table_text(csv.reader(io.StringIO(text), dialect)))]


def _text(path: Path) -> list[Page]:
    return [Page(None, decode(path.read_bytes()))]
