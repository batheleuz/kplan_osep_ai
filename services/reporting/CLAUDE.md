# CLAUDE.md — service de rapports

> Membre du monorepo `osep-ia-dev` (voir `../../CLAUDE.md`). Application autonome : aucun code partagé avec les
> autres membres. Utilisation, configuration et exemples : `README.md`.

Micro-service HTTP **synchrone** (port 8003, `/docs`) : points d'attention déterministes d'un projet
(`POST /v1/warnings` `{id}`), synthèse exécutive et rapport narratif d'un projet ou d'un programme
(`POST /v1/reports` `{type, scope, id}`), synthèse des points d'attention d'un projet ou d'un programme
(`POST /v1/alerts/summary` `{scope, id}`). Créé le 2026-12-10 ; depuis le 2026-12-13, l'appelant n'envoie que
l'identifiant et le service lit les données dans la base de l'application OSEP.

## Règles

- **Le code calcule, le LLM rédige** : chiffres, taux, alertes et décomptes en Python ; le LLM ne reçoit que des
  données formatées (`formatting.py`) et ne recalcule rien.
- **Base de l'application OSEP en lecture seule** (`repository.py`, section `OSEP_DB__*`) : utilisateur limité à
  SELECT, requêtes paramétrées, adresse privée obligatoire, lignes supprimées (`deleted_at`) toujours exclues,
  chaque lecture bornée (`query_timeout_s`, 503 au-delà). Exception assumée à la règle « chaque service possède ses
  données » (décision du 2026-12-13). Calculs budgétaires : voir le README. L'appelant contrôle les droits.
- **Aucune persistance** : seul état, le cache en mémoire des textes (`llm.TextCache`).
- **LLM interne seulement** (`LLM__*`), sur une adresse privée (`sovereignty.py`, au démarrage et avant chaque
  appel), sans redirection. Aucun LLM externe.
- **Jamais de nom, de description ni de texte rédigé dans les journaux** : identifiant, nombre de points, modèle,
  durée. Les erreurs de la base ne journalisent que leur type. Les erreurs du LLM ne journalisent que le type et le code HTTP (le corps peut citer le prompt). Les 400 ne
  recopient pas les valeurs reçues.
- Données envoyées au LLM dans des blocs `prompts.block()` (balise fermante neutralisée) ; sortie convertie en HTML
  sûr (`rendering.py` : markdown-it + nh3, liste blanche `p, br, strong, em, ul, ol, li, h4`).
- Changement des consignes ou des données envoyées au LLM : incrémenter `PROMPT_VERSION` (rapports) ou
  `FORMAT_VERSION` (synthèse) dans `prompts.py`.
- Règles de mise en forme et des points d'attention : testées (`tests/`) ; tout changement s'accompagne de ses tests.

## Structure

`config.py` (`Settings` : `SERVER__`, `OSEP_DB__`, `LLM__`, `ATTENTION__`, `AMOUNTS__`, `CACHE__`, `LLM_PERSONA`,
`STATUS_LABELS`, `DEFAULT_CURRENCY`, `MAX_POINTS`, `TOTAL_TIMEOUT_S`, `LOG_LEVEL`), `schemas.py` (formats de
l'API), `models.py` (projet, composante, budget, programme lus en base), `repository.py` (`OsepRepository` :
lecture de la base, aiomysql), `formatting.py` (devise, montants, pourcentages, dates, description), `attention.py`
(règles, tri, décomptes, digest), `prompts.py` (consignes, `system_prompt`, `block`, `to_json`), `composition.py`
(données mises en forme et messages des trois rédactions), `llm.py` (`Writer` : client OpenAI, relances, cache,
réponse vide = erreur), `rendering.py` (Markdown → HTML sûr, rapport narratif par sections), `api.py` (FastAPI :
routes, 400/401/404/502/503/504), `__main__.py` (uvicorn, arrêt propre). `dev/` : tables OSEP et jeu de
démonstration (dev et tests seulement).

## Commandes

```bash
uv run reporting                                  # depuis services/reporting/ : http://127.0.0.1:8003/docs
uv run --package reporting pytest services/reporting   # depuis la racine : tests sans LLM ni réseau
REPORTING_TEST_MYSQL_PASSWORD=… uv run --package reporting pytest services/reporting   # + lecture sur un vrai MySQL
```
En conteneur : service `reporting` du profil `app` (port 8003 publié sur 127.0.0.1, LLM `http://ollama:11434/v1`,
base `OSEP_DB_*` du `.env` racine). Testé le 2026-12-13 avec `qwen3.5:2b` (Ollama de la machine, `LLM__EFFORT_*=none`)
sur la base de démonstration : les trois endpoints répondent (30 à 90 s par rédaction). Le modèle de 2B commet des
erreurs de fond (attribution d'un point au mauvais projet, contresens) : à revoir avec le banc d'essai.
