# syntax=docker/dockerfile:1
# Image de la passerelle LLM. Contexte : la racine du monorepo (espace de travail uv, uv.lock commun).
#   docker build -f llm-gateway/Dockerfile -t osep-ia/llm-gateway .

FROM ghcr.io/astral-sh/uv:0.13.9 AS uv

# --- Construction : dépendances dans un environnement virtuel autonome ---
FROM python:3.12.12-slim-bookworm AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package llm-gateway --no-editable

# --- Exécution : environnement virtuel + code de l'application, utilisateur non privilégié ---
FROM python:3.12.12-slim-bookworm
RUN useradd --system --uid 10001 --no-create-home app
COPY --from=build /app/.venv /app/.venv
COPY llm-gateway/app /app/app
COPY llm-gateway/services.yaml /app/services.yaml
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /app
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]
# Une seule instance (suivi des jobs en mémoire) et un seul processus : pas de --workers
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
