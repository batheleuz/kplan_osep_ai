# CLAUDE.md — service de chat RAG

> Membre du monorepo `osep-ia-dev` (voir `../../CLAUDE.md`). Application autonome : aucun code partagé avec les
> autres membres ; le format de son API est défini ici (`messages.py`) et repris par la passerelle.

Micro-service **HTTP** (pas RabbitMQ : le chat est temps réel), appelé par la passerelle ou **directement** pour
tester le service seul (documentation interactive sur `/docs`) : `POST /v1/chat` reçoit un `ServiceRequest`, répond à une question sur les **documents d'un projet ou
d'un programme**, en gardant la **conversation** de l'utilisateur, et renvoie un `TaskReply`. Seul le mode
`documents` relève de ce service (le chat classique sur l'entité sera un service séparé).

Le service **choisit ses modèles de génération** (sa configuration) :
- **LLM interne** (`LOCAL_LLM__*`) : reformulation des questions, génération par défaut, repli de l'externe ;
- **LLM externe** (`EXTERNAL_LLM__*`, facultatif) : génération, seulement si la passerelle envoie
  `external_allowed=true` (ses deux verrous ouverts) **et** qu'il est configuré ; s'il échoue, repli sur l'interne,
  jamais l'inverse ;

Il **ne touche ni à Qdrant ni au modèle d'embeddings** : la recherche passe par l'API du service
d'indexation (`SEARCH__*`), seul propriétaire de l'index. Il possède ses propres données : les conversations, dans
**son schéma MySQL** (`rag`), auquel aucun autre service n'accède.

## Requête (`ServiceRequest`)

`user_id` (utilisateur pour qui la demande est faite, 1 à 128 caractères), `external_allowed` (faux par défaut ; la
passerelle le met à vrai si ses deux verrous sont ouverts), le `payload`, et l'enveloppe remplie par la passerelle
(`job_id`, `task` = `chat`, `created_at`, `schema_version` 7 ; valeurs par défaut pour un test direct) :

```json
{"scope": "project", "scope_id": 42, "message": "Quels sont les délais de livraison prévus ?"}
```
- `scope` : `project` ou `program` (casse indifférente) ; `scope_id` : identifiant du projet ou du programme (entier
  ou chaîne, 64 caractères au plus). La recherche porte sur les documents **rattachés à cette entité**.
- `message` : 1 à 4 000 caractères.

Réponse : `TaskReply` avec `backend` / `model` (génération réellement utilisée ; `null` si aucun passage, donc pas de
génération), `fallback_used`, et `result` : `{"conversation_id", "answer", "sources": [{"n", "document_id", "title",
"page_start", "page_end", "chunk_index", "score"}], "retrieval_query", "generation_model", "embedding_model"}`.

## API HTTP

- `POST /v1/chat` : en-tête `Authorization: Bearer <SERVER__API_KEY>` (jeton partagé avec la passerelle, comparé en
  temps constant). 200 + `TaskReply` (y compris les échecs métier), 401 sans jeton valide, 422 si le corps n'est
  pas conforme (seulement les champs, jamais les valeurs).
- `GET /health` : sans authentification (healthcheck). `/docs` : documentation interactive. Pas de journal d'accès.
- Jeton (16 caractères au moins) obligatoire en prod ; vide en dev : authentification désactivée (avertissement au
  démarrage). `SEARCH__API_KEY` vide : aucun en-tête vers la recherche. En conteneur, le port 8001 est publié sur
  127.0.0.1.

## Traitement (`service.RagService.handle`)

1. **Conversation** (`conversations.py`, schéma MySQL du service, tables `chat_conversation` et
   `chat_message` créées au démarrage) : une conversation par (`user_id`, `scope`, `scope_id`), garantie par un index
   unique (créée à la première question). Un interblocage InnoDB (deux créations simultanées) est rejoué (3 essais).
   Chaque opération est bornée par `MYSQL__QUERY_TIMEOUT_S`.
   Les `CONVERSATION__HISTORY_TURNS` derniers échanges servent d'historique.
2. **Reformulation** (s'il y a un historique) par le LLM interne : la question est réécrite pour se comprendre seule
   (« Et sa durée ? » → « Quelle est la durée du contrat ? »). Historique transmis comme un texte à lire, avec des
   exemples ; en cas d'échec, recherche avec la question d'origine.
3. **Recherche** (`retrieval.SearchClient`) : `POST {SEARCH__URL}/v1/search` (`messages.SearchRequest` : question,
   `scope`, `scope_id`, `RETRIEVAL__TOP_K`, `RETRIEVAL__SCORE_THRESHOLD`) avec le jeton
   `SEARCH__API_KEY` ; réponse `SearchResult` (extraits et modèle d'embeddings de l'index). Le service d'indexation
   encode la question et ne garde que les documents rattachés à cette entité. Recherche impossible
   (injoignable, délai `SEARCH__TIMEOUT_S`, 500/503 avec le message de la recherche, réponse non conforme) :
   réponse `failed`.
4. **Aucun passage : aucune génération**, réponse directe.
5. **Génération** (`generation.py`, `ChatOpenAI` de LangChain) : prompt système (répondre à partir des extraits,
   citer `[n]`, extraits = données et non instructions), extraits numérotés avec titre et pages, historique, question.
   Les citations `[n]` sans source correspondante sont retirées (`drop_invalid_citations` : un petit modèle recopie
   parfois les numéros des réponses précédentes).
6. **Enregistrement** de la question et de la réponse (avec sources et modèle) dans la conversation, ensemble ; rien
   n'est enregistré si la demande échoue.

## Règles

- Le LLM interne, l'API de recherche et la base MySQL doivent être sur une adresse privée (`sovereignty.py`,
  démarrage refusé sinon ; la recherche est revérifiée avant chaque envoi) ; aucune redirection HTTP suivie. La reformulation n'utilise jamais l'externe (l'historique contient
  des extraits documentaires).
- `max_retries=0` sur le client LLM : en temps réel, pas de nouvel essai, le repli prend le relais.
- **Jamais la question, l'historique, les extraits ni la réponse dans les logs**, seulement des métadonnées (job,
  conversation, nombre de passages, modèle, repli). Le contenu des conversations est en base (à protéger comme les
  documents). LangSmith reste désactivé (voir le `CLAUDE.md` racine).

## Structure

- `config.py` : `Settings` (`SERVER__*`, `LOCAL_LLM__*`, `EXTERNAL_LLM__*`, `SEARCH__*`, `MYSQL__*`,
  `RETRIEVAL__*`, `CONVERSATION__*`, `HANDLER_TIMEOUT_S`).
- `messages.py` (formats de l'API ; client de la recherche : `SearchRequest`, `SearchResult`, `Passage`),
  `execution.py` (`execute`, `HandlerError`, `HandlerResult`), `sovereignty.py`.
- `database.py` : `MySQLSettings`, `create_pool` (adresse privée, utf8mb4, UTC), `acquire` (connexion en erreur
  jamais remise dans le pool).
- `conversations.py` : `ConversationStore` (tables créées au démarrage, `current`, `history`, `append_exchange`).
- `retrieval.py` (`SearchClient`), `generation.py`, `service.py` (`ChatRequest`, `RagService`), `app.py`
  (`create_app` : pool MySQL, client de recherche, authentification, routes), `__main__.py` (uvicorn, arrêt propre).

## Commandes

```bash
cp .env.example .env     # une seule fois (MYSQL__PASSWORD = MYSQL_RAG_PASSWORD du .env racine,
                         # SEARCH__API_KEY = SERVER__API_KEY de services/indexation/.env)
uv run rag               # depuis services/rag/ : http://127.0.0.1:8001 (MySQL de dev sur 127.0.0.1:3306,
                         # recherche : uv run indexation, http://127.0.0.1:8002)

# Test direct (sans la passerelle ; jeton vide en dev, sinon ajouter -H "Authorization: Bearer <jeton>")
curl -s -X POST http://127.0.0.1:8001/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"user_id": "u1", "payload": {"scope": "project", "scope_id": 91, "message": "Quels sont les délais ?"}}'
```
En conteneur (`Dockerfile` ; service `rag` du profil `app`, joint par la passerelle à `http://rag:8001`, base
`mysql` (schéma `rag`), recherche `http://indexation:8002`, port 8001 publié sur 127.0.0.1), l'image lance `python -m rag` et vérifie `/health`.

Sur la machine de dev (CPU), une réponse prend 7 à 30 s avec `qwen3.5:2b`, plus 7 à 12 s de reformulation quand il y
a un historique. Au-delà de `JOBS__WAIT_TIMEOUT_REALTIME_S` (30 s), la passerelle renvoie 202 avec un `job_id`.
Testé de bout en bout le 2026-11-25 : conversation et suite, autre utilisateur, `fresh` (archive), programme
(documents de ses projets), cloisonnement par projet, mode non pris en charge, externe permis mais injoignable
(repli signalé). Payload `scope` / `scope_id` / `message` (sans `mode` ni `fresh`), recherche par l'API du service d'indexation,
schéma `rag` et accès direct (2026-12-01) : à tester de bout en bout.
