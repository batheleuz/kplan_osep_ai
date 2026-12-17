# syntax=docker/dockerfile:1
# Image du service de chat RAG (API HTTP, port 8001). Contexte : la racine du monorepo (espace de travail uv, uv.lock commun).
#   docker build -f services/rag/Dockerfile -t osep-ia/rag .

FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

# --- Construction : environnement virtuel autonome (paquets installés, non éditables) ---
FROM python:3.12.12-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package rag --no-editable

# --- Exécution : uniquement l'environnement virtuel, utilisateur non privilégié ---
FROM python:3.12.12-slim-bookworm
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
# LangSmith (embarqué par langchain-core) explicitement désactivé : aucun texte ne doit partir vers l'extérieur
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
WORKDIR /app
USER app
EXPOSE 8001
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=4)"]
# Python directement (pas `uv run`) : il reçoit SIGTERM et termine proprement les réponses en cours
CMD ["python", "-m", "rag"]
