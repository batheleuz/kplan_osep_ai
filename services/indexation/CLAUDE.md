# CLAUDE.md — service d'indexation

> Membre du monorepo `osep-ia-dev` (voir `../../CLAUDE.md`). Application autonome : aucun code partagé avec les
> autres membres. Refonte en Python de l'indexation de l'application PHP (abandonnée) : `DocumentTextExtractor`,
> `DocumentStorage`, `TextChunker`.

Micro-service **propriétaire de l'index des documents** (collection Qdrant) et du modèle d'embeddings : il est le
seul à écrire et à lire l'index. Un seul processus (`uv run indexation`) :
- **API HTTP** (`api.py`, documentation interactive sur `/docs`, testable sans la passerelle) :
  `POST /v1/indexation` (indexer un document), `POST /v1/search` (recherche, appelée par le chat RAG),
  `GET /health` ;
- **consommateur de la file** de la passerelle (`worker.py`, en tâche de fond) : lit `llm_gateway.tasks.indexation`
  et répond dans la file `reply_to` (`llm_gateway.results.indexation`). Désactivable (`RABBITMQ__ENABLED=false`)
  pour tester le service seul ; si RabbitMQ est injoignable, l'API fonctionne et la connexion est retentée toutes les
  5 s.

Depuis le 2026-12-14, la demande ne porte que **l'identifiant du document** : le service lit le reste dans la table
`document` de **la base de l'application OSEP, en lecture seule** (`documents.py`, section `OSEP_DB__*`, utilisateur
limité à SELECT ; exception à la règle « chaque service possède ses données », comme le service de rapports). Le
format de l'API est défini ici (`messages.py`) : ses clients (passerelle, chat RAG) le reprennent.

## Indexation d'un document (`messages.IndexationRequest`)

```json
{"id": 1234}
```
`id` : identifiant du document (`document.id`, entier positif ; `"1234"` accepté). Le service lit dans la table
`document` (`deleted_at` nul) : `name` (titre des extraits ; son extension donne le type MIME, table intégrée à
Python), `path` (clé du fichier dans le stockage, extension comprise), `related_to_object_type` (casse ignorée, nom
court d'une classe PHP accepté, puis table `OBJECT_TYPES` : `project` ou `program`) et `related_to_object_id`.
Échecs définitifs (`failed`, 422 en HTTP) : document inexistant ou supprimé, chemin vide, rattachement non pris en
charge. Base injoignable ou lecture trop longue (`OSEP_DB__QUERY_TIMEOUT_S`) : échec passager (nouvel essai pour la
file, 503 en HTTP).

- **HTTP** : `POST /v1/indexation` avec ce corps ; traitement synchrone (délai `HANDLER_TIMEOUT_S`), réponse 200 avec
  le résultat. Pas de nouvel essai différé : un échec passager répond 503.
- **File** : `TaskMessage` (`job_id`, `task` = `indexation`, `created_at`, `reply_to`, `payload` = ce corps,
  `schema_version` 7) ; réponse `TaskReply` (`status`, `result`, `error`) avec le même `correlation_id`.

Résultat : `{"document_id", "related_to_object_type", "related_to_object_id", "format", "pages", "ocr_pages", "chunks", "collection",
"embedding_model", "dimension", "duration_ms"}`.

## Pipeline (`handler.IndexationService.index`)

0. **Lecture du document** (`documents.py`) dans la table `document` de la base OSEP (voir plus haut).
1. **Téléchargement** (`storage.py`) : stockage privé, disque local ou S3/Garage selon `STORAGE__DRIVER` (objet
   `<STORAGE__S3_PREFIX>/<path>` du bucket `STORAGE__S3_BUCKET` : l'application range ses fichiers sous `private/`
   mais enregistre `path` sans ce dossier ; identifiants `STORAGE__S3_*` du service), copié dans un dossier temporaire
   supprimé à la fin. Chemin `..` refusé, taille limitée (`STORAGE__MAX_BYTES`).
2. **Extraction** (`extraction.py`) : PDF avec `pdftotext` page par page, et OCR des pages sans texte (`pdftoppm`
   puis `tesseract -l fra`) ; images : OCR ; docx (paragraphes et tableaux), pptx (une page par diapositive),
   xlsx / xls (une page par feuille), csv, txt, md. Format d'après le type MIME, sinon d'après l'extension.
3. **Découpage** (`chunking.py`) : `RecursiveCharacterTextSplitter` sur les pages mises bout à bout, extraits de
   `CHUNKING__MIN_SIZE` à `CHUNKING__MAX_SIZE` caractères (1 200 à 1 800, chevauchement 200 ; un extrait trop court
   est fusionné avec le suivant si possible), chacun avec `page_start` / `page_end`.
4. **Embeddings** (`embeddings.embed`, aussi utilisé par la recherche) avec le modèle `EMBEDDINGS__MODEL`
   (dimension `EMBEDDINGS__DIMENSION`, serveur `EMBEDDINGS__BASE_URL`) : le **titre du document en tête de chaque
   extrait** (`handler.embedding_text`).
5. **Qdrant** (`store.py`) : la collection est vérifiée avant le calcul des vecteurs (même modèle, même dimension),
   puis les extraits du document sont remplacés (suppression par `document_id`, identifiants déterministes). Charge
   utile (format propre au service) : `document_id`, `related_to_object_type`, `related_to_object_id`, `title`, `format`, `chunk_index`,
   `page_start`, `page_end`, `text` (sans le titre), `embedding_model`, `indexed_at`. Index sur `document_id`,
   `related_to_object_type`, `related_to_object_id`, `embedding_model`.

## Recherche (`POST /v1/search`)

`{"query", "scope": "project" | "program", "scope_id", "top_k", "score_threshold"}` → `{"passages": [{document_id,
chunk_index, score, text, title, page_start, page_end}], "embedding_model"}`. Question encodée avec le modèle de
l'index ; filtre sur `related_to_object_type` = `scope`, `related_to_object_id` = `scope_id` et `embedding_model`
(seuls les documents rattachés à cette entité ; ceux des projets d'un programme ne sont pas inclus) ; collection absente : liste vide. Délai
`SEARCH_TIMEOUT_S`. Logs : périmètre, nombre d'extraits et durée, jamais la question.

## Codes HTTP et échecs

- 401 sans jeton valide (`Authorization: Bearer <SERVER__API_KEY>`, comparé en temps constant ; aucun contrôle si
  `SERVER__API_KEY` est vide, en dev : avertissement au démarrage, jeton obligatoire en prod) ; 422 corps non
  conforme (seulement les champs en erreur, jamais les valeurs).
- **Définitifs** (`HandlerError` : format non pris en charge, fichier introuvable, accès au stockage refusé, aucun
  texte, collection d'un autre modèle) : 422 pour l'indexation, 500 pour la recherche ; dans la file, réponse
  `failed` immédiate.
- **Passagers** (`TransientError` : serveur d'embeddings, stockage ou Qdrant injoignables ou en erreur 5xx ; délai
  dépassé en HTTP) : 503 en HTTP. Dans la file, `RetryPolicy` : le message est republié dans
  `llm_gateway.tasks.indexation.attente` (sans consommateur) avec une expiration de `RETRY__DELAY_S`, puis RabbitMQ le
  renvoie en fin de file principale ; en-tête `x-tentatives` ; après `RETRY__MAX_ATTEMPTS` tentatives, réponse
  `failed`. Au-delà de 60 s, le client de la passerelle a reçu 202 et consulte `GET /v1/tasks/{job_id}`.
- Erreur inattendue : « Erreur interne du service » (500 en HTTP), détail en DEBUG seulement.
- **Pas de `nack(requeue=True)`** : sous RabbitMQ 4, il remet le message en tête de file sans incrémenter
  `x-delivery-count` (boucle infinie constatée le 2026-11-25).
- Une file classique n'expire un message qu'une fois en tête : tous les messages doivent avoir le même délai
  (changer `RETRY__DELAY_S` alors que la file d'attente contient des messages retarde les nouveaux).

## Règles

- **Seul propriétaire de l'index** : aucun autre service n'accède à Qdrant ; le format des points peut évoluer ici
  sans toucher aux autres. Les autres passent par `POST /v1/search`.
- **Le modèle d'embeddings vient de la configuration du service**, pas des demandes, et sert aux extraits comme aux
  questions. Changer de modèle impose de tout réindexer.
- Le serveur d'embeddings doit être sur une adresse privée (`sovereignty.py`, vérifié au démarrage et avant chaque
  envoi). Aucune redirection HTTP suivie.
- **Pas de mélange de modèles** dans la collection (dimension et `embedding_model` vérifiés à l'écriture et à la
  recherche).
- **Jamais le texte, le nom du document ni la question dans les logs**, seulement des métadonnées (identifiant,
  projet, format, pages, pages OCR, extraits, durée). La sortie d'erreur des outils n'apparaît qu'en DEBUG.
- Format de l'API : un changement incompatible du message de la file incrémente `SCHEMA_VERSION` (avec la
  passerelle) ; un changement incompatible de l'API HTTP passe en `/v2`.
- Outils externes lancés sans shell, avec délai (`EXTRACTION__COMMAND_TIMEOUT_S`). LangSmith reste désactivé (voir
  le `CLAUDE.md` racine).

## Structure

`config.py` (`Settings` : `SERVER__`, `RABBITMQ__`, `RETRY__`, `EMBEDDINGS__`, `STORAGE__`, `EXTRACTION__`,
`CHUNKING__`, `QDRANT__`, `HANDLER_TIMEOUT_S`, `SEARCH_TIMEOUT_S`, `LOG_LEVEL`), `messages.py` (formats de l'API),
`errors.py` (`HandlerError`, `TransientError`), `sovereignty.py`, `storage.py`, `extraction.py`, `chunking.py`,
`embeddings.py`, `store.py` (index Qdrant : écriture, recherche, `qdrant_call`), `handler.py`, `worker.py`
(`QueueWorker`, `RetryPolicy`, `RabbitMQSettings`), `api.py` (FastAPI), `__main__.py` (uvicorn, arrêt propre).

## Commandes

```bash
cp .env.example .env     # une seule fois (SERVER__API_KEY vide en dev : pas de jeton)
uv run indexation        # depuis services/indexation/ : http://127.0.0.1:8002/docs (pdftotext et tesseract absents
                         # de la machine de dev : PDF et images seulement en conteneur)

# Test direct (sans la passerelle ; jeton vide en dev, sinon ajouter -H "Authorization: Bearer <jeton>")
curl -s -X POST http://127.0.0.1:8002/v1/indexation \
  -H "Content-Type: application/json" \
  -d '{"id": 1}'
curl -s -X POST http://127.0.0.1:8002/v1/search \
  -H "Content-Type: application/json" -d '{"query": "délais de livraison", "scope": "project", "scope_id": 91}'
```
En conteneur (`Dockerfile` : poppler-utils, tesseract-ocr, tesseract-ocr-fra ; image d'environ 680 Mo), l'image lance
`python -m indexation`, publie le port 8002 sur 127.0.0.1 et vérifie `/health`. Les fichiers locaux sont lus dans le
volume `documents_data` (lecture seule). Testé le 2026-11-25 de bout en bout (passerelle, RabbitMQ, ce service,
bge-m3, Qdrant, puis chat RAG citant titre et pages) : PDF (page texte + page scannée), image, docx, pptx, xlsx, csv,
md, refus (format, fichier absent, chemin `..`), échecs passagers puis `failed`. API HTTP (2026-12-01) et lecture de
la table `document` (2026-12-14) : à tester de bout en bout.
