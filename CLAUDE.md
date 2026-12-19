# CLAUDE.md — osep-ia-dev (monorepo IA)

Monorepo des fonctions d'IA : la passerelle LLM et les micro-services métier (messages RabbitMQ pour l'indexation,
appels HTTP pour le chat RAG et pour sa recherche dans l'index). Chaque membre est une application **autonome** (ses
dépendances, sa config, son Dockerfile, son API) : aucun code partagé. Le dépôt est commun pour que les formats des
API et leurs clients évoluent ensemble.

## Structure

```
osep-ia-dev/
├── pyproject.toml        espace de travail uv : un seul .venv et un seul uv.lock à la racine
├── docker-compose.yml    stack de dev : RabbitMQ, Qdrant, MySQL ; profil `app` : Ollama, passerelle et services
├── docker/mysql/init/    initialisation du MySQL de dev (un schéma et un utilisateur par service : `rag`)
├── .dockerignore         jamais de .env ni de .venv dans les images
├── .env.example          identifiants de l'infrastructure de dev (copier en .env)
├── llm-gateway/          passerelle sans base : routage déterministe, verrous de l'externe, dispatch (RabbitMQ ;
│                         HTTP pour le chat), suivi des jobs (voir son CLAUDE.md)
└── services/
    ├── indexation/       micro-service d'indexation (API HTTP :8002 et file RabbitMQ), propriétaire de l'index
    │                     Qdrant : stockage, extraction (OCR), découpage, embeddings, recherche (voir son CLAUDE.md)
    ├── rag/              micro-service de chat RAG (API HTTP :8001) : conversations (son schéma MySQL), recherche
    │                     par l'API de l'indexation, génération, repli (voir son CLAUDE.md)
    └── reporting/        micro-service de rapports (API HTTP synchrone :8003) : points d'attention déterministes,
                          synthèse exécutive, rapport narratif, synthèse des points d'attention, à partir de la
                          base de l'application OSEP lue en lecture seule (voir son README)
```

## Architecture en bref

Client → `POST /v1/tasks` sur la passerelle → elle cherche la tâche dans son **annuaire** (`llm-gateway/services.yaml`,
décision du 2026-12-16 : une tâche par opération, `service.opération`, transport, latence, endpoint ; tâche inconnue
refusée) et transmet la demande au service :
- **indexation** (asynchrone) : publie un `TaskMessage` (`payload` transmis tel quel) dans
  `llm_gateway.tasks.indexation` ; le service publie un `TaskReply` dans `llm_gateway.results.indexation` ;
- **chat RAG** (temps réel) : `POST http://rag:8001/v1/chat` avec un `ServiceRequest` (`user_id`, `external_allowed`
  décidé par les deux verrous de la passerelle, `payload` : `scope`, `scope_id`, `message`) et le jeton
  `RAG_API_KEY` ; le service choisit ses modèles (sa configuration), garde la conversation (son schéma MySQL),
  cherche les extraits par `POST http://indexation:8002/v1/search` (jeton `SEARCH_API_KEY`) et renvoie le
  `TaskReply` (avec le moteur et le modèle réellement utilisés) dans la réponse HTTP ;
- **rapports** (temps réel) : `reporting.warnings`, `reporting.report`, `reporting.alerts_summary` → `POST` à
  `http://reporting:8003` (`/v1/warnings`, `/v1/reports`, `/v1/alerts/summary`) avec le payload tel quel et le jeton
  `REPORTING_API_KEY` ; 2xx → `succeeded` (`result` = réponse du service), sinon `failed` (`error` = `detail`,
  `service_status` = code reçu).

→ la passerelle renvoie le résultat au client (directement, ou 202 + `job_id` au-delà du délai de la tâche).

**Service de rapports** (2026-12-10) : API HTTP synchrone (`POST /v1/warnings` `{id}`, `/v1/reports`
`{type, scope, id}`, `/v1/alerts/summary` `{scope, id}`), joignable par la passerelle (tâches `reporting.*`, depuis
le 2026-12-16) ou directement (reste à décider s'il faut imposer la passerelle). Depuis le 2026-12-13, l'application
n'envoie que l'identifiant du projet ou du programme : le service lit le reste dans **la base de l'application OSEP,
en lecture seule** (`OSEP_DB__*`, utilisateur limité à SELECT). Le code calcule l'exécution budgétaire, les points
d'attention et les chiffres ; le LLM interne (`LLM__*`, adresse privée obligatoire) rédige à partir de données déjà
formatées.

**Services testables séparément** (décision du 2026-12-01) : chaque service publie son API HTTP (documentation
interactive `/docs`), joignable sans la passerelle :
`http://localhost:8002` (indexation : `POST /v1/indexation`, `POST /v1/search`), `http://localhost:8001` (chat :
`POST /v1/chat`), `http://localhost:8003` (rapports). Le service d'indexation peut tourner sans RabbitMQ (`RABBITMQ__ENABLED=false`). **Jetons** :
`Authorization: Bearer …` exigé seulement si le jeton du service est défini (`SERVER__API_KEY`, en conteneurs
`RAG_API_KEY` / `SEARCH_API_KEY` / `REPORTING_API_KEY` du `.env` racine) ; **vides en dev** (authentification
désactivée, signalée au démarrage), **obligatoires en prod** (16 caractères au moins). Les clients n'envoient l'en-tête
que si leur jeton est défini (`RAG__API_KEY` et `REPORTING__API_KEY` de la passerelle, `SEARCH__API_KEY` du chat).

**Microservices, chacun propriétaire de ses données** (décision du 2026-12-01) : aucun service ne lit les données
d'un autre ; il passe par ses messages ou son API. **Exceptions** : le service de rapports (décision du 2026-12-13)
et l'indexation (table `document`, décision du 2026-12-14) lisent la base de l'application OSEP (pas celle d'un autre
service), en lecture seule.
- **Passerelle** : aucune base, aucun métier, aucune validation des `payload` (chaque service valide les siens).
- **Indexation** : l'application cliente envoie `{"id"}` (identifiant du document, décision du 2026-12-14) ; le
  service lit `name`, `path` et le rattachement (projet ou programme) dans la table `document` de la base de
  l'application (`OSEP_DB__*`, lecture seule), télécharge le fichier (`path` dans le stockage) et fait tout le pipeline avec **son** modèle d'embeddings (`EMBEDDINGS__*`). Il est le **seul
  propriétaire de l'index Qdrant** : le chat RAG y cherche par son API, qui encode la question avec le même modèle.
- **Chat RAG** : ses conversations sont dans **son schéma MySQL** (`rag` : `chat_conversation`, `chat_message`,
  créées par le service), avec un utilisateur limité à ce schéma. Un serveur MySQL (8.4) peut héberger les schémas
  de plusieurs services, jamais partagés entre eux.

## Règles du monorepo

- **Aucun code partagé** entre membres (décision du 2026-12-01 : plus de paquet `contracts`). Chaque service définit
  le format de son API dans son `messages.py` et le publie (OpenAPI `/docs`) ; ses clients en reprennent une copie
  (`llm-gateway/app/messages.py` ; `services/rag/src/rag/messages.py` pour la recherche). Chaque membre a aussi sa
  copie du garde-fou de souveraineté (`sovereignty.py`).
- **Changement de format** : dans le même commit, mettre à jour le service et ses clients. Un changement
  incompatible incrémente `SCHEMA_VERSION` (messages de la passerelle, 7 aujourd'hui) ou la version de l'API HTTP
  (`/v2`). Champs inconnus ignorés partout (compatibilité ascendante).
- **Chaque service possède ses données** (base, schéma, collection) : aucun autre n'y accède directement.
- Consommateur RabbitMQ (indexation, `worker.QueueWorker`) : valide le message, publie la réponse dans `reply_to`
  avec le bon `correlation_id`, **puis** acquitte le message (remis dans la file si la réponse ne part pas).
  `HandlerError` devient une réponse `failed` avec son message, toute autre exception « Erreur interne du service »
  (détail en DEBUG seulement). **Échecs passagers** : `TransientError`, réessayés plus tard (`RetryPolicy`, file
  `<file>.attente` à expiration). Arrêt propre sur SIGTERM.
- API HTTP des services (FastAPI, uvicorn) : jeton comparé en temps constant (s'il est défini), erreurs 422 limitées aux
  champs (jamais les valeurs), pas de journal d'accès, arrêt propre sur SIGTERM. Le chat renvoie le modèle de
  génération réellement utilisé (`backend`, `model`, `fallback_used`), que la passerelle journalise.
- **Modèles** : aucun modèle dans les messages ni dans la passerelle. Chaque service utilise ceux de **sa**
  configuration : l'indexation `EMBEDDINGS__*` (extraits et questions de la recherche), le chat `LOCAL_LLM__*` et
  `EXTERNAL_LLM__*` (l'externe n'étant utilisé que si `external_allowed`). Chaque service lit ses secrets (clé de
  l'API externe, Qdrant, base…) dans son environnement.
- **Embeddings : un seul propriétaire**, le service d'indexation (`indexation.embeddings.embed()`), pour les extraits
  (titre + extrait) comme pour les questions : le même modèle est garanti sans configuration à synchroniser.
- **LangChain sans LangSmith** : les services qui utilisent LangChain ne définissent jamais `LANGSMITH_TRACING` /
  `LANGCHAIN_TRACING_V2` (le traçage enverrait des textes documentaires vers un service externe).
- Chaque membre a son `.env.example` ; les `.env` ne sont jamais commités.
- Code, commentaires et messages d'erreur en français.

## Commandes

```bash
cp .env.example .env                           # identifiants de dev (une seule fois)
uv sync --all-packages                         # installer tous les membres (à la racine)

# Mode 1 : tout en conteneurs
docker compose --profile app up -d --build     # Ollama, RabbitMQ, Qdrant, passerelle (http://localhost:8000), services
docker compose exec ollama ollama pull bge-m3      # modèles dans le volume d'Ollama (une seule fois)
docker compose exec ollama ollama pull qwen3.5:2b
docker compose --profile app ps                # état et santé
docker compose logs -f llm-gateway rag         # journaux (audit JSON de la passerelle)

# Mode 2 : infrastructure en conteneurs, passerelle et services sur la machine (uv run, Ollama de la machine)
docker compose up -d                           # RabbitMQ, Qdrant, MySQL (ports sur 127.0.0.1 uniquement)
cd llm-gateway && uv run fastapi dev app/main.py   # lancer la passerelle (lit llm-gateway/.env)
cd services/indexation && uv run indexation        # service d'indexation, http://127.0.0.1:8002/docs (lit son .env)
cd services/rag && uv run rag                      # service de chat RAG, http://127.0.0.1:8001/docs (lit son .env)
cd services/reporting && uv run reporting          # service de rapports, http://127.0.0.1:8003/docs (lit son .env)
uv run --package reporting pytest services/reporting   # tests du service de rapports (sans LLM)
uv run --package llm-gateway pytest llm-gateway         # tests de la passerelle (annuaire, routage HTTP simulé)
```

Infrastructure de dev (`docker-compose.yml`, projet `osep-ia`) :
- **RabbitMQ 4.4.1** : AMQP sur 5672, gestion sur http://localhost:15672. Utilisateur `RABBITMQ_USER` /
  `RABBITMQ_PASSWORD` du `.env` racine (`guest` n'existe pas), à reporter dans `llm-gateway/.env`. Le cookie Erlang
  est passé en argument (contournement d'un `eacces` sur cette machine). Volume persistant `osep-ia_rabbitmq_data`.
- **MySQL 8.4** (`mysql`) : sur 127.0.0.1:3306, un schéma par service propriétaire de données, aujourd'hui `rag`
  (créé par l'image, `MYSQL_DATABASE`). À la première création du volume, `docker/mysql/init/01-osep.sh` crée
  l'utilisateur `rag` (droits sur son schéma seulement, ni DELETE ni DROP), avec `MYSQL_RAG_PASSWORD` du `.env`
  racine. Volume `osep-ia_mysql_data` (à recréer s'il a été initialisé avant le 2026-12-01 : ancienne base `osep`).
- **Qdrant 1.20.2** : HTTP sur 6333 (tableau de bord `/dashboard`), gRPC sur 6334, télémétrie désactivée, clé
  `QDRANT_API_KEY` (vide en dev). Volume `osep-ia_qdrant_data`.
- **Ollama 0.40.16** : profils `app` et `ollama`, joint par les conteneurs à `http://ollama:11434/v1`, publié sur
  **11435** de la machine. Volume `osep-ia_ollama_data` (`bge-m3`, `qwen3.5:2b`). Les conteneurs ne peuvent **pas**
  joindre l'Ollama installé sur la machine (port 11434, utilisé en mode 2) : il n'écoute que sur 127.0.0.1, et le
  pare-feu bloque le trafic des conteneurs vers la machine (constaté le 2026-11-24).
- **Applications** (profil `app`, images `osep-ia/<membre>:dev`, une par membre, construites depuis la racine) :
  `llm-gateway` (port 8000), `indexation` (port 8002, fichiers locaux dans le volume `documents_data`, `STORAGE_*` du
  `.env` racine), `rag` (port 8001 ; il attend que l'indexation soit saine, et la passerelle qu'il le soit),
  `reporting` (port 8003, LLM de l'Ollama du conteneur, base `OSEP_DB_*` : MySQL de l'application sur le réseau
  externe `kplan_default`, hôte `kplan-mysql-1` (son alias `mysql` est ambigu avec notre service), base `kplan` ;
  `REPORTING_*` du `.env` racine). **Collisions de noms sur `kplan_default`** (constatées le 2026-12-19) : kplan y
  publie les alias `mysql`, `rabbitmq`, `qdrant`, `garage`, `redis`… ; un service branché sur ce réseau
  (indexation, reporting) joint donc nos conteneurs par des alias propres : `osep-ia-rabbitmq`, `osep-ia-qdrant`
  (le Garage et le MySQL visés sont bien ceux de kplan). Stockage S3 de l'application : fichiers sous `private/`
  (`STORAGE_S3_PREFIX=private`), `path` de la table `document` sans ce dossier. Ports
  publiés sur 127.0.0.1, healthcheck `/health` pour tous. Leur configuration
  vient du `.env` racine (identifiants, `RAG_API_KEY`, `SEARCH_API_KEY`, `MYSQL_*_PASSWORD`, `LLM_BASE_URL`, `EMBEDDINGS_BASE_URL`, modèles, `EXTERNAL_LLM_*` :
  verrous pour la passerelle, modèle et clé pour le service rag) ; les `.env` des membres ne servent
  qu'en mode 2. Images : construction avec uv (`uv sync --frozen --no-dev --package <membre> --no-editable`), puis
  seul l'environnement virtuel est copié dans une image `python:3.12.12-slim-bookworm`, utilisateur non root `app`,
  lancée avec `python` directement (SIGTERM reçu : arrêt propre).
- `docker compose down` arrête la stack en gardant les données ; `docker compose down -v` **efface** les volumes.

Ajouter un service : créer `services/<nom>/pyproject.toml` (paquet `src/<nom>`, build hatchling, ses propres
dépendances), avec son API et son `messages.py`, puis `uv sync --all-packages`. Copier un
`Dockerfile` existant (changer le nom du paquet) et ajouter le service au profil `app` de `docker-compose.yml`. Si le paquet a été
installé avant que ses sources existent : `uv sync --all-packages --reinstall-package <nom>`.

## Feuille de route du monorepo (étape par étape)

- [x] 1. Dépôt unique à la racine et paquet `contracts` (messages v3), passerelle branchée dessus
- [x] 2. `docker-compose.yml` de dev : RabbitMQ, Qdrant, Ollama en profil optionnel
- [x] 3. Socle commun des services (`contracts/worker.py`) et service `services/indexation/`, fonctionnel de bout en bout
  (passerelle, RabbitMQ, bge-m3, Qdrant), testé le 2026-11-24
- [x] 4. Service `services/rag/` (chat RAG : recherche dans Qdrant, génération via LangChain, repli signalé par
  `TaskReply.fallback_used`), testé le 2026-11-24
- [x] 5. Dockerfiles des services et de la passerelle, ajoutés à `docker-compose.yml` (profil `app`, avec Ollama en
  conteneur), testés de bout en bout le 2026-11-24
- [x] 6. Chat RAG en HTTP (passerelle → service RAG, jeton partagé) au lieu de RabbitMQ ; contrat 3.2.0
  (`ServiceRequest`, `execute()`), testé de bout en bout le 2026-11-25
- [x] 7. Indexation refondue (abandon du PHP) : le service télécharge (local / S3), extrait (OCR), découpe (pages),
  encode (titre en tête), écrit dans Qdrant, avec nouveaux essais différés ; testée de bout en bout le 2026-11-25 et
  le 2026-11-26. Depuis l'étape 11, l'application fournit le projet et le programme du document (rattachement résolu
  de son côté)
- [x] 8. Chat RAG : modèles dans la configuration du service (la passerelle ne transmet que `external_allowed` et
  `user_id`), payload `context` / `id` / `mode` / `message` / `fresh`, conversations en base, recherche
  limitée au projet ou au programme (`program_id` à l'indexation) ; contrat 4.0.0 ; testé de bout en bout le 2026-11-25
- [x] 9. Nettoyage (2026-11-26) : seules l'indexation et le chat RAG restent au catalogue ; plus de modèle dans la
  passerelle ni dans `TaskMessage` (bloc `llm`, `LOCAL_LLM__*` supprimés) ; `LLMBlock` déplacé dans le service RAG ;
  `Worker` prend directement `RabbitMQSettings` ; contrat 5.0.0
- [x] 10. Base MySQL unique (2026-11-26) : PostgreSQL retiré, conversations du chat RAG dans MySQL ; la passerelle
  vérifie seulement l'existence du document, le service d'indexation le lit en base (`contracts.mysql`) ; contrat
  6.0.0 ; testé de bout en bout (indexation, refus, chat avec relance et `fresh`, accès concurrents, coupure de la
  base)
- [ ] 11. Architecture entièrement en microservices (2026-12-01) : chaque service possède ses données et publie son
  API, testable sans la passerelle. Passerelle sans base ni validation des payload ; demande d'indexation complète
  fournie par l'application (`document_id`, `name`, `path`, `related_to_object_type`, `related_to_object_id`) ;
  payload du chat `scope` / `scope_id` / `message` ; service d'indexation (API
  `POST /v1/indexation` et `POST /v1/search`, plus la file) seul propriétaire de Qdrant et des embeddings ;
  conversations dans le schéma MySQL `rag` ; paquet `contracts` supprimé (formats dans chaque service, copies chez
  les clients) ; format v7. **Reste : test de bout en bout**
- [ ] 12. Service de rapports `services/reporting/` (2026-12-10) : API HTTP synchrone, points d'attention
  déterministes, synthèse exécutive et rapport narratif (projet ou programme), synthèse des points d'attention ;
  LLM interne seulement, cache en mémoire. Depuis le 2026-12-13 : payloads réduits à l'identifiant, lecture de la
  base OSEP (lecture seule), testé avec `qwen3.5:2b` sur la base de démonstration. **Reste** : codes réels des
  statuts, table des activités (nombre d'activités des composantes), décision : imposer la passerelle (joignable
  par elle depuis le 2026-12-16, tâches `reporting.*`) ou garder l'appel direct
- [ ] 13. Indexation par identifiant (2026-12-14) : payload `{"id"}`, le service lit la table `document` de la base de
  l'application (lecture seule, `OSEP_DB__*`, même base que le service de rapports). **Reste** : test de bout en bout
  sur la base kplan (valeurs réelles de `related_to_object_type`)
- [ ] 14. Annuaire des services de la passerelle (2026-12-16) : `llm-gateway/services.yaml` (une tâche par opération,
  adresses privées vérifiées au démarrage, jetons par variable), format `http` générique (payload = corps, 2xx →
  `succeeded`, sinon `detail` et `service_status`), rapports routés (`reporting.*`), `GET /v1/catalog` ; tests sans
  infrastructure (`uv run --package llm-gateway pytest llm-gateway`). **Reste** : test de bout en bout par la passerelle
