# syntax=docker/dockerfile:1
# Image du service d'indexation. Contexte : la racine du monorepo (espace de travail uv, uv.lock commun).
#   docker build -f services/indexation/Dockerfile -t osep-ia/indexation .

FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

# --- Construction : environnement virtuel autonome (paquets installés, non éditables) ---
FROM python:3.12.12-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package indexation --no-editable

# --- Exécution : uniquement l'environnement virtuel, utilisateur non privilégié ---
FROM python:3.12.12-slim-bookworm
# Extraction : pdftotext / pdftoppm (poppler) et OCR en français (tesseract)
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-fra \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
# OMP_THREAD_LIMIT=1 : tesseract mono-thread (plus rapide sur peu de CPU que son parallélisme interne)
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 OMP_THREAD_LIMIT=1
WORKDIR /app
USER app
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health', timeout=4)"]
# API HTTP (port 8002) et consommateur de la file dans un seul processus. Python directement (pas `uv run`) : il reçoit
# SIGTERM et termine proprement les traitements en cours
CMD ["python", "-m", "indexation"]
