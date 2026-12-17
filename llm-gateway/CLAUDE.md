# CLAUDE.md — llm-gateway

> Membre du monorepo `osep-ia-dev` (voir `../CLAUDE.md`). Application autonome : les formats des services viennent
> de leurs API (référence dans chaque service), repris dans `app/messages.py`.

Passerelle LLM agnostique par laquelle transitent **toutes** les demandes d'IA du projet.
Elle prolonge le service IA de la Phase 1 (qui journalise déjà les appels au LLM externe).

## Exigences du cahier des charges (non négociables)

- **Routage par latence, déterministe** : c'est la *tâche* déclarée par l'appelant qui choisit le service et
  le modèle, jamais un LLM qui devine l'intention.
  - **Asynchrone → modèle local souverain (nœud GPU)** : indexation et embeddings RAG (seul service asynchrone
    existant) ; plus tard classification documentaire, résumés, prédictif, suggestions (chacun un service, déclaré
    dans l'annuaire `services.yaml` quand il existe).
  - **Instantané (chat RAG) → API externe en option**, sous conditions strictes ; sinon local.
- **Embeddings exclusivement locaux** (bge-m3 ou multilingual-e5-large) alimentant Qdrant. Aucun contenu
  documentaire ne doit partir vers l'extérieur pour l'indexation. Les services d'indexation et de chat RAG
  configurent le même modèle d'embeddings (`EMBEDDINGS__MODEL`) et refusent de démarrer s'il n'est pas local.
- **Agnostique du moteur** : API compatible OpenAI. vLLM en production, Ollama / llama.cpp en dev.
- **Modèle local** : candidats Mistral, Llama 3.x et Qwen2.5, départagés par un banc d'essai sur un corpus réel.
  Le nom du modèle vient toujours de la configuration, jamais du code.
- **Journalisation** de chaque demande (tâche, moteur, modèle, latence, statut), **sans le contenu**. Les appels
  réels aux LLM sont faits par les micro-services : la passerelle journalise les décisions de routage et les résultats.

## Architecture : une seule ressource publique, routée par l'annuaire des services

La passerelle **ne réalise aucune fonction métier, n'appelle aucun LLM et ne configure aucun modèle**. Elle ne
connaît les services que par son **annuaire** (`services.yaml`, décision du 2026-12-16) : chaque tâche publique
(`service` ou `service.opération`) y déclare son transport, sa classe de latence et, en HTTP, le service (adresse,
jeton), le chemin de l'endpoint, le format d'échange et le délai d'appel. Ajouter un service ou un endpoint se fait
dans l'annuaire, sans code ; une tâche absente de l'annuaire est refusée (422) et le client ne fournit jamais
d'adresse. Tâches déclarées :
- **`indexation`** (asynchrone, RabbitMQ) : **une file de requêtes** et **une file de réponse** ;
- **`chat`** (temps réel, HTTP `POST /v1/chat` du service RAG, format `task_reply`, externe possible) ;
- **`reporting.warnings`**, **`reporting.report`**, **`reporting.alerts_summary`** (temps réel, HTTP
  `/v1/warnings`, `/v1/reports`, `/v1/alerts/summary` du service de rapports, format `http`).

Pour chaque requête `POST /v1/tasks` (champ `task` déclaré) :
1. tâche déclarée `external` (chat RAG) : elle évalue ses **deux verrous** et transmet seulement
   `external_allowed` (le service choisit ses modèles dans sa configuration), avec le `user_id` ;
2. elle **transmet** la demande : publication dans la file du service (`TaskMessage`), ou `POST` HTTP à l'endpoint :
   enveloppe `ServiceRequest` (format `task_reply`) ou payload tel quel (format `http`) ;
3. le service répond : dans **sa** file de réponse ou dans la réponse HTTP (`TaskReply` ; pour le chat, avec le
   moteur et le modèle réellement utilisés). Format `http` : 2xx → `succeeded`, `result` = corps JSON ; autre code →
   `failed`, `error` = `detail` du service (ou les champs en erreur d'un 422, jamais les valeurs), code reçu dans
   `service_status` ;
4. la passerelle renvoie le résultat à l'utilisateur : directement s'il arrive dans le délai de la classe de
   latence, sinon 202 avec un `job_id`, puis `GET /v1/tasks/{job_id}`. L'appel HTTP continue en tâche de fond
   après le 202 : le comportement public est le même pour tous les transports.

```
client ──POST /v1/tasks──▶ passerelle
              ┌───────────────┴──────────────────┐
              ▼ asynchrone {payload}              ▼ HTTP (annuaire) : POST <service>/<chemin> (jeton)
  RabbitMQ : llm_gateway.tasks.<tâche>      chat : {user_id, external_allowed, payload} → TaskReply
              ▼                             reporting.* : payload → corps JSON / detail
  micro-service (indexation, résumé…)              │
              ▼                                    │
  RabbitMQ : llm_gateway.results.<tâche>           │
              └───────────────┬──────────────────┘
client ◀── 200 / 502 / 202 + job_id ── passerelle (GET /v1/tasks/{job_id} si 202)
```

La passerelle ne parle ni aux LLM, ni au modèle d'embeddings, ni à Qdrant.

## Règles de conception

- **Les applications passent par la passerelle** : RabbitMQ pour les tâches asynchrones, HTTP pour les autres. Les
  API des services restent joignables directement pour les tester seuls (décision du 2026-12-01), protégées par
  leur jeton (`RAG__API_KEY`, `REPORTING__API_KEY` côté passerelle). L'adresse de chaque service de l'annuaire doit
  être privée (`assert_local_endpoint` au chargement de l'annuaire, démarrage refusé sinon).
- **Aucune validation des `payload`** : la passerelle les transmet tels quels ; chaque service valide les siens et
  répond `failed` avec les champs en erreur (502 pour le client).
- **Externe seulement pour les tâches déclarées `external`** dans l'annuaire (temps réel, format `task_reply` : le
  chat) ; `raison_moteur` vaut `tache_sans_externe` pour les autres tâches temps réel.
- **Modèles** : l'indexation et le chat RAG utilisent ceux de leur configuration ; aucun modèle ne circule dans les
  messages. **Aucune clé d'API LLM ne circule** (ni RabbitMQ, ni HTTP).
- **L'externe est une permission, pas un modèle imposé** : la passerelle décide (deux verrous, fermés par défaut)
  et transmet `external_allowed` au chat RAG, qui l'utilise s'il est configuré, avec repli sur l'interne, jamais
  l'inverse. Une tâche asynchrone ne peut jamais recevoir l'externe (l'autorisation se déduit de la latence).
- **Chat RAG : l'externe ne sert qu'à la génération** ; la recherche passe par l'API du service d'indexation, qui
  encode la question avec son modèle d'embeddings local (celui de l'index).
- Codes HTTP publics : 200 `succeeded`, 502 `failed`, 202 `pending`, 404 job inconnu ou expiré, 422 requête invalide
  (dont `user_id` absent pour le chat ; un `payload` non conforme est signalé par le service : 502 `failed`), 503 RabbitMQ injoignable, publication non
  confirmée ou service RAG injoignable. Un délai d'appel dépassé, une réponse
  HTTP autre que 200 ou une réponse non conforme rendent le job `failed`.
- **Journal d'audit** (`app/audit.py`) : une ligne JSON par événement sur la sortie standard. **Jamais de `payload`
  ni de `result`** (testé avec des marqueurs secrets). La raison de la décision sur l'externe (`raison_moteur`) est
  journalisée pour chaque demande, et `backend_reason()` est la seule source de la décision, donc décision et raison
  ne peuvent pas diverger.
- Code, commentaires et messages d'erreur en français.

## Stack et commandes

- Python ≥ 3.12, membre de l'espace de travail `uv` du monorepo (`package = false`) : FastAPI, `aio-pika`
  (RabbitMQ), `httpx` (appel du service RAG), `pydantic-settings`. **Aucune base de données**, aucun code partagé. Un seul `.venv` et un seul `uv.lock`, à la racine.
- Configuration via `.env` (modèle : `.env.example`). Ne jamais commiter `.env`.

```bash
uv sync --all-packages          # installer les dépendances (depuis la racine du monorepo)
uv run fastapi dev app/main.py  # lancer en dev depuis llm-gateway/ (http://localhost:8000/docs)

# Infrastructure de dev (RabbitMQ, Qdrant, MySQL) : docker compose, depuis la racine (voir ../CLAUDE.md)
(cd .. && docker compose up -d)

# En conteneur : image construite par `Dockerfile` (contexte = racine du monorepo), service `llm-gateway` du profil
# `app`. uvicorn, un seul processus (suivi des jobs en mémoire), sans journal d'accès (l'audit JSON suffit),
# configuration par le .env racine, healthcheck sur /health.
(cd .. && docker compose --profile app up -d --build)

ollama serve                    # moteur local de dev, utilisé par les micro-services (qwen3.5:2b, bge-m3)
```

Machine de dev : 2 CPU et 7 Go de RAM. Pour les services qui appellent Ollama, le premier appel après un
chargement à froid peut prendre 30 à 60 s (environ 20 s pour bge-m3). `OLLAMA_KEEP_ALIVE=-1` garde le modèle en mémoire.

## Structure actuelle

- `services.yaml` : l'annuaire (copié dans l'image, lu par `yaml.safe_load`). Sections `services` (par nom : `url`
  privée, `api_key_env` : nom de la variable du jeton, `health`, `connect_timeout_s`) et `tasks` (par nom :
  `transport`, `latency`, `service`, `path`, `format` : `http` ou `task_reply`, `timeout_s`, `wait_s`, `external`). Valeurs
  `"${VAR}"` / `"${VAR:-défaut}"` lues dans l'environnement, puis dans le `.env`. Chemin : `SERVICES_FILE`.
- `app/main.py` : application FastAPI (`lifespan` : charge l'annuaire, refuse de démarrer s'il est invalide),
  `GET /health` (RabbitMQ et healthcheck de chaque service HTTP), `GET /v1/catalog` (tâches acceptées, sans les
  adresses), **`POST /v1/tasks`** et **`GET /v1/tasks/{job_id}`**.
- `app/schemas.py` : `TaskRequest` (`task` : nom de l'annuaire, `payload`, `external_authorized` faux par défaut,
  `user_id` obligatoire pour les tâches `task_reply`, cru sur parole en attendant l'authentification), et
  `TaskResult` (`job_id`, `task`, `status`, `backend`, `model`, `fallback_used`, `service_status`, `result`,
  `error`). `backend` et `model` sont ceux **réellement utilisés** par le chat RAG (`null` sinon) ; `service_status`
  est le code HTTP d'un service au format `http` (`null` sinon).
- `app/catalog.py` : `load_catalog()` (lecture, validation stricte, champs inconnus refusés, adresses privées),
  `Catalog`, `ServiceSpec`, `TaskSpec` (`Latency`, `Transport`, `ReplyFormat`), `environment()`. `backend_reason()`
  évalue les conditions de l'externe dans l'ordre (`BackendReason` : `tache_asynchrone`, `tache_sans_externe`,
  `externe_desactive`, `verrou_config_ferme`, `autorisation_absente`, `externe_autorise`) : seul `externe_autorise`
  donne `external_allowed=true`.
- `app/dispatch.py` : `Dispatcher(settings, catalog)` et `JobStore`. Il enregistre le job **avant** l'envoi, puis :
  - RabbitMQ : publie un `TaskMessage` (connexion paresseuse, topologie idempotente limitée aux tâches RabbitMQ,
    confirmations de publication, `mandatory`) et consomme les files de réponse (`_on_reply`, qui acquitte toujours) ;
  - HTTP : `_call_service` envoie le corps (`ServiceRequest` ou payload) à l'endpoint de la tâche (client `httpx`
    sans redirection, jeton du service en `Authorization: Bearer` s'il est défini, délai `timeout_s` de la tâche) en
    tâche de fond, qui termine toujours le job (`_calls` garde les références ; annulées à l'arrêt).
  Il attend le délai de la classe de latence. Réponses `TaskReply` validées par `_parse_reply` (contrat v7) ; format
  `http` traduit par `_finish_http` (`service_error` : `detail` tronqué, ou champs en erreur). `_finish` termine le
  job et journalise. Une réponse non conforme rend le job `failed`, et l'erreur ne cite que **les champs en erreur,
  jamais les valeurs** reçues.
- `app/audit.py` : `setup_audit_logging()` (formateur JSON, logger `llm_gateway.audit`, niveau `LOG_LEVEL`) et
  `audit(evenement, **champs)`, qui tronque `erreur` à 300 caractères. Événements : `tache.routee` (avant l'envoi :
  `service`, `transport`, `destination` (file ou URL), `externe_permis`, `raison_moteur`,
  `autorisation_externe_demandee`, `utilisateur`, `identifiant` (`id` du payload s'il est un entier ou une chaîne
  courte : document, projet…)),
  `tache.terminee` (statut, moteur et modèle réellement utilisés, `repli`, `statut_service`, `duree_ms`,
  `reponse_conforme` : `null` si aucune réponse exploitable, `erreur`), `tache.en_attente`, `tache.publication_echouee`, `reponse.ignoree`,
  `rabbitmq.injoignable`, `service.injoignable`.
- `app/messages.py` : formats d'échange avec les services RabbitMQ et `task_reply` (`Backend`, `TaskMessage`,
  `ServiceRequest`, `TaskReply`, `SCHEMA_VERSION` 7 ; `task` y est le nom de la tâche), repris de leur référence
  (`services/*/src/*/messages.py`), et `invalid_fields`.
- Garde-fou de souveraineté : `app/sovereignty.py` (`assert_local_endpoint()`), appelé par `load_catalog()` pour
  chaque service de l'annuaire. Il résout l'hôte de son `url` et lève `SovereigntyError`
  (démarrage refusé) si une adresse est publique ou si l'hôte ne se résout pas. Les services refont la vérification
  pour leurs modèles (LLM interne, embeddings), leur base et la recherche.
- `app/config.py` : `Settings` avec trois sections imbriquées (variables `SECTION__CHAMP`) : `external_llm`
  (`EXTERNAL_LLM__ENABLED` et `EXTERNAL_LLM__ALLOW_DOCUMENT_CONTEXT` : les verrous seulement, le modèle externe est
  dans le service RAG), `rabbitmq` (`RABBITMQ__*`) et `jobs` (`JOBS__WAIT_TIMEOUT_*`, `JOBS__RESULTS_TTL_S`), plus
  `services_file` (`SERVICES_FILE`) et `log_level` (`LOG_LEVEL`). Adresses et jetons des services : variables
  référencées par l'annuaire (`RAG__URL`, `RAG__API_KEY`, `REPORTING__URL`, `REPORTING__API_KEY` : 16 caractères
  au moins, vides en dev, aucun en-tête alors).
- `tests/` : annuaire (`test_catalog.py`) et routage HTTP avec services simulés (`test_dispatch.py`, sans RabbitMQ) :
  `uv run --package llm-gateway pytest llm-gateway` depuis la racine.

## Feuille de route (une étape à la fois, chacune validée avant la suivante)

- [x] 1. Configuration : `config.py`, `.env.example` (depuis le 2026-11-26, plus aucun modèle : verrous de l'externe,
  RabbitMQ, service RAG, jobs)
- [x] 2. Catalogue des tâches et décision sur l'externe ; depuis le 2026-12-16, annuaire `services.yaml` chargé par
  `catalog.py` (indexation, chat, trois opérations des rapports)
- [x] ~~3. Clients LLM avec repli~~ et ~~4. endpoint interne de génération~~ : **retirés**. Les micro-services
  appellent eux-mêmes leurs modèles ; le repli de l'externe est géré par le service RAG.
- [x] ~~5. Endpoint interne d'embeddings~~ : **retiré**. Les embeddings relèvent des services.
- [x] 6. Ressource publique unique `/v1/tasks` : dispatch par RabbitMQ (requête/réponse), et en HTTP pour le chat
  RAG (depuis le 2026-11-25) : `dispatch.py`
- [x] 7. Journal d'audit structuré des demandes : `audit.py` (nommé ainsi pour ne pas masquer le module standard `logging`)
- [ ] 8. Tests de la décision sur l'externe, des garde-fous et du dispatch : `tests/` (**suspendue le 2026-11-24** ; plan :
  tests unitaires sans infrastructure, plus tests d'intégration RabbitMQ marqués `integration` sur des files `test_llm_gateway.*`)
- [ ] 9. Banc d'essai des modèles candidats (**suspendue le 2026-11-24**). La passerelle n'appelant plus de LLM,
  l'emplacement est à décider : dépôt à part `model-bench/` (recommandé) ou `bench/` ici.

## Décisions prises

- `POST /route` (classification d'intention par LLM) supprimé : le routage est déterministe.
- **Toutes les demandes d'IA passent par la passerelle**. Les tâches asynchrones passent par RabbitMQ (une file de
  requêtes et une file de réponse par service). **Le chat RAG passe en HTTP** (décision du 2026-11-25) : la passerelle
  appelle directement le service RAG, réponse complète (pas de streaming pour l'instant), la passerelle gardant les
  verrous de l'externe, l'audit et le 202 + `job_id`.
- **Le chat RAG choisit ses modèles** (décision du 2026-11-25) : LLM interne, LLM externe et embeddings sont dans
  sa configuration ; la passerelle ne transmet que `external_allowed` et le `user_id`. **L'indexation** prend aussi
  son modèle d'embeddings dans sa configuration. Le bloc `llm` (modèle local imposé aux tâches asynchrones) et
  `LOCAL_LLM__*` de la passerelle ont été **supprimés** le 2026-11-26 (contrat 5.0.0) : l'indexation ne s'en servait
  pas. Un futur service asynchrone prendra lui aussi ses modèles dans sa configuration.
- **Conditions pour l'API externe** (chat RAG seulement, qui contient par nature des extraits documentaires) :
  1. `EXTERNAL_LLM__ENABLED=true` ;
  2. verrou 1 : `EXTERNAL_LLM__ALLOW_DOCUMENT_CONTEXT=true` (faux par défaut) ;
  3. verrou 2 : `external_authorized: true` dans la requête publique. L'application cliente vérifie les droits de
     l'utilisateur ; la passerelle la croit, en attendant l'authentification.
  Si une seule condition manque, `external_allowed` est faux et le service reste sur l'interne.
- **Chat RAG, payload** (décision du 2026-12-01) : `{"scope": "project" | "program", "scope_id", "message"}`.
  Conversations conservées par le service RAG dans son schéma MySQL, une par utilisateur et entité.
- **Connexion RabbitMQ par variables séparées** : `RABBITMQ__HOST`, `PORT`, `USERNAME`, `PASSWORD`, `VHOST`, `TLS`,
  passées directement à `aio_pika.connect_robust()`. Aucune URL n'est construite, donc pas d'encodage à gérer
  (testé avec `p@ss:w/rd#1%`). Le mot de passe (`SecretStr`) n'est jamais affiché ni journalisé. `guest/guest` ne
  marche qu'en local : en prod, un utilisateur dédié, avec des droits limités à `llm_gateway.*`, et `TLS=true`.
- **RabbitMQ, valeurs par défaut** (toutes surchargeables par l'environnement) : exchange direct durable
  `llm_gateway.tasks`, clé de routage = nom de la tâche, file de requêtes `llm_gateway.tasks.<tâche>` et file de
  réponse `llm_gateway.results.<tâche>` (préfixes `RABBITMQ__QUEUE_PREFIX` / `RABBITMQ__REPLY_QUEUE_PREFIX`),
  messages persistants. `correlation_id` = `job_id`.
- **Délais d'attente** (tous transports) : `wait_s` de la tâche dans l'annuaire (depuis le 2026-12-17 : chat 120 s,
  rapports et synthèse des points d'attention 330 s, pour que la réponse arrive directement malgré la lenteur du LLM
  sur CPU), sinon celui de sa classe de latence : temps réel `JOBS__WAIT_TIMEOUT_REALTIME_S` (30 s), asynchrone
  `JOBS__WAIT_TIMEOUT_ASYNC_S` (60 s). Au-delà : 202 avec `job_id`, puis `GET /v1/tasks/{job_id}`
  (résultat conservé `JOBS__RESULTS_TTL_S`, 1 h). Un appel HTTP dure au plus le `timeout_s` de sa tâche dans
  l'annuaire (chat 300 s, rapports 330 s, points d'attention 30 s).
- **Annuaire des services** (décision du 2026-12-16) : routage déterministe par un fichier déclaratif plutôt que par
  un classifieur (un modèle tel que JEV a été écarté : service hébergé, donc contraire à la souveraineté, et routage
  probabiliste). Une tâche par opération (`service.opération`), l'annuaire servant de liste blanche. Les services
  HTTP au format `http` gardent leur API (payload = corps de la requête) ; le format `task_reply` reste réservé
  aux services qui ont besoin de l'enveloppe (`user_id`, `external_allowed`).
- **Architecture entièrement en microservices** (décision du 2026-12-01, format v7) : chaque service possède ses
  données, et aucun ne lit celles d'un autre. La passerelle n'a **aucune base** et ne fait aucun métier ; l'indexation
  lit le document dans la base de l'application, en lecture seule (depuis le 2026-12-14), et est **seule
  propriétaire de l'index Qdrant** (le chat RAG y cherche par son API
  `POST /v1/search`) ; le chat RAG garde ses conversations dans **son schéma MySQL** (`rag`). Un même serveur MySQL
  peut héberger plusieurs schémas, un par service, chacun avec son utilisateur limité à son schéma. Plus de
  PostgreSQL (décision du 2026-11-26).
- **Plus de paquet partagé `contracts`** (décision du 2026-12-01) : chaque service définit et publie son API (OpenAPI
  `/docs`), ses clients en reprennent les formats. La cohérence repose sur `schema_version` et les tests.
- **Indexation** (décision du 2026-12-14, remplace celle du 2026-12-01) : `payload` = `{"id"}` (identifiant du
  document), transmis tel quel ; le service d'indexation lit le nom, le chemin et le rattachement dans la table
  `document` de la base de l'application (la passerelle reste sans base). Un payload invalide, un document
  inexistant ou supprimé, ou un fichier absent se signale par l'échec du job (502 `failed`, message du service).
- **Format des messages, v7** (2026-12-01), défini par les services :
  `TaskMessage` (RabbitMQ : `job_id`, `task`, `created_at`, `reply_to`, `payload`), `ServiceRequest` (HTTP :
  `job_id`, `task`, `created_at`, `user_id`, `external_allowed`, `payload`), `TaskReply` (`job_id`, `task`,
  `status`, `result`, `error`, `backend`, `model`, `fallback_used`).
- **Deux rôles, deux modèles distincts** (dev) : **génération** locale = `qwen3.5:2b` (`LOCAL_LLM__MODEL` du service RAG, en
  attendant le banc d'essai Mistral / Llama 3.x / Qwen2.5), **embeddings** = `bge-m3` (`EMBEDDINGS__MODEL` du
  service d'indexation). `qwen3.5:2b` ne fait pas d'embeddings : Ollama répond 501 (« does not support embeddings »), testé le 2026-11-24.
- Modèle d'embeddings (configuré dans le service d'indexation, qui encode aussi les questions) : **bge-m3, choix provisoire** (1024 dimensions, 8192 tokens, sans
  préfixe). À confirmer par le banc d'essai (Recall@5 et MRR face à multilingual-e5-large) **avant la première
  vraie indexation**, car changer de modèle oblige à tout réindexer. Installé dans Ollama en dev le 2026-11-24.
- Qdrant tourne dans un conteneur et se configure **côté services** (indexation et RAG). La collection doit avoir la même
  dimension que le modèle (1024 pour bge-m3).

## Décisions en attente

- **Suivi des jobs en mémoire** : une seule instance de la passerelle est possible pour l'instant (avec plusieurs
  instances, l'une pourrait consommer la réponse destinée à une autre, et `GET /v1/tasks/{job_id}` d'un chat ne
  trouverait le job que sur l'instance qui l'a lancé), et les jobs en cours sont perdus au redémarrage. Pour passer à plusieurs instances : un stockage partagé (Redis, par exemple) et un routage des
  réponses vers la bonne instance.
- **Authentification des clients** : la passerelle croit `external_authorized` et `user_id` sur parole. Il faut
  authentifier les applications clientes (et les utilisateurs) avant la production.
- **Service de rapports** : joignable par la passerelle depuis le 2026-12-16 (tâches `reporting.*`), et encore
  directement. À décider : imposer le passage par la passerelle à l'application (puis réserver l'API directe aux
  tests).
- Liste exacte des services métier, avec leurs noms de file.
- Fournisseur externe visé : nommé, ou générique (compatible OpenAI).
