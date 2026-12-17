# Service de rapports OSEP

Micro-service HTTP **synchrone** qui produit :

1. les **points d'attention** d'un projet, calculés par des règles déterministes, sans LLM ;
2. des **rapports rédigés par un LLM** sur un projet ou un programme : **synthèse exécutive** ou **rapport
   narratif** ;
3. une **synthèse des points d'attention** d'un projet ou d'un programme, rédigée par un LLM.

**Le code calcule, le LLM rédige.** Les chiffres, ratios, alertes et décomptes sont calculés en Python. Le LLM ne
reçoit que des données déjà calculées et mises en forme (montants, taux, dates), et des consignes lui interdisant
d'inventer ou de recalculer.

L'appelant n'envoie qu'un **identifiant** : le service lit le projet ou le programme dans la **base de l'application
OSEP, en lecture seule** (utilisateur limité à SELECT), puis calcule le reste. L'appelant reste responsable du
contrôle des droits des utilisateurs. Aucune écriture, aucune persistance : seul un cache en mémoire des textes
rédigés (même modèle et même prompt donnent le même texte), perdu au redémarrage. Chaque réponse contient le
résultat final : pas de file de messages, de tâche de fond ni de polling.

**Par la passerelle** (depuis le 2026-12-16) : `POST http://localhost:8000/v1/tasks` avec `task` =
`reporting.warnings`, `reporting.report` ou `reporting.alerts_summary` et le corps habituel dans `payload`. La
réponse du service est dans `result` ; en échec, son `detail` est dans `error` et son code dans `service_status`.
La passerelle attend la réponse jusqu'à 330 s pour les rédactions (`wait_s` de son annuaire) et 30 s pour les points
d'attention ; au-delà, elle répond 202 avec un `job_id` (`GET /v1/tasks/{job_id}`).

```bash
curl -s localhost:8000/v1/tasks -H 'Content-Type: application/json' \
  -d '{"task": "reporting.report", "payload": {"type": "executive_summary", "scope": "project", "id": 42}}'
```

## Lancement

```bash
# Sur la machine (depuis services/reporting/, après `uv sync --all-packages` à la racine du monorepo)
cp .env.example .env        # une seule fois, puis renseigner OSEP_DB__*
uv run reporting            # http://127.0.0.1:8003/docs

# En conteneur (depuis la racine du monorepo) : service `reporting` du profil `app` (OSEP_DB_* du .env racine ;
# par défaut, le MySQL de l'application sur le réseau externe kplan_default : hôte kplan-mysql-1, base kplan)
docker compose --profile app up -d --build reporting
docker compose exec ollama ollama pull qwen3.5:2b   # si le modèle n'est pas encore dans le volume d'Ollama

# Tests (sans LLM ni réseau) ; ceux de la lecture de la base demandent un MySQL (voir tests/test_repository.py)
uv run --package reporting pytest services/reporting
REPORTING_TEST_MYSQL_PASSWORD=<mot de passe root du MySQL de dev> uv run --package reporting pytest services/reporting
```

Documentation OpenAPI générée par FastAPI : `/docs` (interactive), `/redoc`, `/openapi.json`.

### Base de démonstration (dev)

`dev/osep_schema.sql` reprend les six tables lues (d'après leurs `describe`), `dev/osep_demo_data.sql` un jeu de
données : programme 1 (PSN) avec ses propres lignes budgétaires, projet 42 (PNCR : sur-engagement, retards), projet
43 (planifié, sans ligne budgétaire), projet 44 (supprimé, donc introuvable), projet 45 (hors programme, échéance
dépassée). Chargement dans le MySQL de dev (schéma `osep`, utilisateur `reporting` en lecture seule) :

```bash
# depuis la racine du monorepo ; MYSQL_PWD : mot de passe root (MYSQL_ROOT_PASSWORD du .env racine)
export MYSQL_PWD="$(grep '^MYSQL_ROOT_PASSWORD=' .env | cut -d= -f2-)"
{ echo "CREATE DATABASE osep CHARACTER SET utf8mb4; USE osep;"
  cat services/reporting/dev/osep_schema.sql services/reporting/dev/osep_demo_data.sql
  echo "CREATE USER 'reporting'@'%' IDENTIFIED BY '<mot de passe>'; GRANT SELECT ON osep.* TO 'reporting'@'%';"
} | docker compose exec -T -e MYSQL_PWD mysql mysql -uroot --default-character-set=utf8mb4
```

`--default-character-set=utf8mb4` est indispensable : sans lui, le client du conteneur envoie les accents en latin1
et ils sont stockés doublement encodés (« connectivitÃ© »).

## Configuration (variables d'environnement)

Toutes ont une valeur par défaut ; voir `.env.example`. En conteneur, elles viennent du `.env` racine
(`docker-compose.yml`).

| Variable | Défaut | Rôle |
|---|---|---|
| `SERVER__HOST` / `SERVER__PORT` | `127.0.0.1` / `8003` | Adresse d'écoute |
| `SERVER__API_KEY` | vide | Clé (16 caractères au moins) attendue en `Authorization: Bearer …`. Vide : pas d'authentification (dev seulement, signalé au démarrage) |
| `OSEP_DB__HOST` / `OSEP_DB__PORT` | `localhost` / `3306` | Base MySQL de l'application. **Adresse privée obligatoire** : démarrage refusé sinon |
| `OSEP_DB__USERNAME` / `OSEP_DB__PASSWORD` / `OSEP_DB__DATABASE` | `reporting` / vide / `osep` | Utilisateur limité à SELECT |
| `OSEP_DB__TLS` | `false` | `true` en prod si la base est sur une autre machine |
| `OSEP_DB__CONNECT_TIMEOUT_S` / `OSEP_DB__QUERY_TIMEOUT_S` / `OSEP_DB__POOL_SIZE` | `5` / `10` / `5` | Délai de connexion, durée maximale d'une lecture (au-delà : 503), connexions |
| `STATUS_LABELS` | `{}` | Libellés des statuts en JSON (`{"in_progress": "En cours"}`) ; un statut absent est transmis tel qu'en base |
| `DEFAULT_CURRENCY` | `XOF` | Devise si ni le projet ni son programme n'en ont |
| `LLM__BASE_URL` | `http://localhost:11434/v1` | API compatible OpenAI (Ollama, vLLM). **Adresse privée obligatoire** : démarrage refusé sinon, revérifiée avant chaque appel |
| `LLM__MODEL` | `qwen3.5:2b` | Modèle de rédaction |
| `LLM__API_KEY` | vide | Si le serveur en exige une |
| `LLM__TEMPERATURE` / `LLM__MAX_TOKENS` | `0.2` / `1500` | Génération |
| `LLM__TIMEOUT_S` / `LLM__MAX_RETRIES` | `120` / `2` | Délai par tentative, relances (connexion, 408, 429, 5xx) |
| `LLM__EFFORT_MEDIUM` / `LLM__EFFORT_LOW` | `medium` / `low` | Valeur de `reasoning_effort` pour les rapports (effort moyen) et la synthèse (effort faible). Vide : non envoyé ; `none` : raisonnement désactivé (**indispensable sur la machine de dev** : avec `medium`, 504 après 300 s) |
| `TOTAL_TIMEOUT_S` | `300` | Délai total d'une rédaction, relances comprises (au-delà : 504) |
| `LLM_PERSONA` | persona OSEP / MCTN | Premier bloc du prompt système |
| `ATTENTION__OVERDUE_PROGRESS` | `99.5` | Échéance dépassée si l'avancement est inférieur |
| `ATTENTION__BEHIND_GAP` | `20` | Écart minimal temps écoulé − avancement (points) |
| `ATTENTION__UNDERSPEND_GAP` | `30` | Écart minimal temps écoulé − décaissement (points) |
| `ATTENTION__OVERCOMMIT_FACTOR` | `1.001` | Sur-engagement si engagé > alloué × facteur |
| `AMOUNTS__BILLION` / `AMOUNTS__MILLION` | `1e9` / `1e6` | Seuils des formes abrégées « Md » et « M » |
| `MAX_POINTS` | `30` | Points détaillés envoyés au LLM pour la synthèse |
| `CACHE__TTL_S` / `CACHE__MAX_ENTRIES` | `3600` / `256` | Cache des textes rédigés (0 : désactivé) |
| `LOG_LEVEL` | `INFO` | Journaux : métadonnées seulement (identifiant, nombre de points, modèle, durée), jamais les noms ni les textes |

Les seuils des points d'attention et des montants sont **à valider avec le métier**.

## Données lues dans la base OSEP

Lignes supprimées (`deleted_at` non nul) toujours exclues, dans toutes les tables.

**Exécution budgétaire d'une ligne** (`budget_line`) :

| Indicateur | Calcul |
|---|---|
| Alloué | `budget_line.allocated_budget` |
| Engagé | Σ `budget_log.amount` de type `commitment`, rattachés à une allocation (`budget_allocation`) de la ligne |
| Décaissé | même chose avec le type `disbursement` |
| Restant | alloué − engagé |

Une écriture sans allocation (`budget_allocation_id` nul) n'est pas comptée.

- **Projet** : somme de ses lignes (`budget_line.project_id`). Taux d'engagement et de décaissement (sur l'alloué)
  seulement si l'alloué est positif. Sans aucune ligne : « Aucune ligne budgétaire renseignée dans OSEP. » (ce n'est
  pas un budget à 0). `total_budget` = alloué. Devise : celle du projet, sinon celle de son programme.
- **Programme** : `allocated_budget` = `program.allocated_budget` (enveloppe déclarée) ; `total_budget`,
  `committed_budget`, `disbursed_budget` = sommes de **ses propres lignes** (`budget_line.program_id`), sans celles
  de ses projets ; `remaining_budget` = total − engagé ; `global_progression` = moyenne de l'avancement de ses
  projets (avancement absent compté 0). Si les lignes ne sont saisies qu'au niveau des projets, les budgets du
  programme valent 0.
- **Composantes** (`component`) : nom, sigle, statut, avancement, budget, dates. Le nombre d'activités n'est pas
  transmis (schéma de la table des activités non fourni).

## Endpoints

Exemples sans clé (dev), sur la base de démonstration ; en prod, ajouter `-H "Authorization: Bearer <clé>"`.

### `POST /v1/warnings` : points d'attention d'un projet (sans LLM)

```bash
curl -s -X POST http://127.0.0.1:8003/v1/warnings -H "Content-Type: application/json" -d '{"id": 42}'
```

Réponse : `entity` (`id`, `name`, `acronym`), `warnings` (triés par sévérité), `counts` (`total`, `by_severity`,
`projects_concerned`), `digest` (groupes par type, avec titre et explication ; groupes vides omis), `computed_at`.
Un point : `{"severity": "high", "type": "budget_overcommit", "label": "Sur-engagement budgétaire : engagé (…) >
alloué (…)", "entity": {"type": "project", "id": 42, "name": "…", "acronym": "PNCR"}, "progress_unknown": false}`.

Règles, évaluées dans cet ordre (`progress` absent : compte comme 0, s'écrit « avancement non renseigné ») :

| type | sévérité | condition |
|---|---|---|
| `schedule_overdue` | high | fin < aujourd'hui et avancement < 99,5 |
| `schedule_behind` | medium | sinon, si temps écoulé − avancement ≥ 20 |
| `budget_overcommit` | high | alloué > 0 et engagé > alloué × 1,001 |
| `budget_underspend` | medium | alloué > 0 et temps écoulé − décaissé/alloué ≥ 30 |

Temps écoulé = (aujourd'hui − début) / (fin − début), borné entre 0 et 100 %, absent si une date manque ou si
fin ≤ début.

### `POST /v1/reports` : synthèse exécutive ou rapport narratif

```bash
curl -s -X POST http://127.0.0.1:8003/v1/reports -H "Content-Type: application/json" \
  -d '{"type": "executive_summary", "scope": "project", "id": 42}'
curl -s -X POST http://127.0.0.1:8003/v1/reports -H "Content-Type: application/json" \
  -d '{"type": "narrative_report", "scope": "program", "id": 1}'
```

`type` : `executive_summary` | `narrative_report` ; `scope` : `project` | `program` ; `id` : celui du projet ou du
programme. Un seul pipeline : lecture de la base, points d'attention calculés (ceux du projet, ou de tous les
projets du programme), données mises en forme (montants en forme complète et abrégée, pourcentages à une décimale,
dates JJ/MM/AAAA, statuts par leur libellé, description nettoyée et tronquée à 1 500 caractères, champs nuls
retirés), message au LLM en blocs balisés, effort moyen :
- projet : `<donnees_projet>` : `name`, `acronym`, `description`, `start_date`, `end_date`, `total_budget`,
  `status`, `progress`, `currency`, `components`, `execution_budgetaire` (`devise`, `alloue`, `engage`, `decaisse`,
  `restant`, `taux_engagement`, `taux_decaissement`), `points_attention` ;
- programme : `<donnees_programme>` : `name`, `acronym`, `description`, `currency`, `total_budget`,
  `allocated_budget`, `committed_budget`, `disbursed_budget`, `remaining_budget`, `global_progression`,
  `projects_count`, `projects` (`name`, `acronym`, `status`, `progress`, `total_budget`) ; puis
  `<points_attention>` (points de ses projets, avec leur `entity`).

Réponse : `type`, `scope`, `entity` (`id`, `name`, `acronym`), `markdown`, `html` (sûr : `p`, `br`, `strong`, `em`,
`ul`, `ol`, `li`, `h4` ; pour le rapport narratif, un `<h4>` par section), `warnings` utilisés, `generated_at`,
`model`, `prompt_version`.

### `POST /v1/alerts/summary` : synthèse des points d'attention d'un projet ou d'un programme

```bash
curl -s -X POST http://127.0.0.1:8003/v1/alerts/summary -H "Content-Type: application/json" \
  -d '{"scope": "program", "id": 1}'
```

Le périmètre transmis au LLM est « Projet Nom (SIGLE) » ou « Programme Nom (SIGLE) ». Les décomptes portent sur
**tous** les points ; seuls les `MAX_POINTS` (30) premiers, les plus sévères, sont détaillés au LLM
(`points_non_transmis` compte les autres). Sans aucun point, la réponse est « Aucun point d'attention détecté sur ce
périmètre. », **sans appel au LLM** (`model` : `null`). Effort faible.

Réponse : `scope`, `entity`, `summary_markdown`, `summary_html`, `counts`, `digest` (comme `/v1/warnings`),
`format_version`, `warnings_count`, `generated_at`, `model`.

#### Quand régénérer la synthèse (à la charge de l'appelant)

Le service est **sans état** : il ne planifie rien et ne conserve aucune synthèse. L'appelant :
- conserve la dernière synthèse réussie avec ses métadonnées, et la garde affichée si une régénération échoue
  (502 / 503 / 504) ;
- planifie la régénération (par exemple toutes les heures) et ne régénère que si nécessaire :
  - le nombre de points a changé (`warnings_count`, ou `counts.total` de `/v1/warnings`, sans LLM, pour un projet) ;
  - `format_version` du service est plus récent que celui de la synthèse conservée (les données envoyées au LLM ont
    changé) ;
  - la synthèse a plus d'une heure (`generated_at`).

## Erreurs

| Code | Cas | Corps |
|---|---|---|
| 400 | Entrée invalide (`id` non entier ou ≤ 0, `scope` ou `type` inconnu) | `{"detail": [{"loc", "msg", "type"}]}` : le détail de validation, sans les valeurs reçues |
| 401 | Clé d'API absente ou invalide | `{"detail": "Clé d'API absente ou invalide."}` |
| 404 | Projet ou programme inexistant ou supprimé | `{"detail": "Projet introuvable."}` / `{"detail": "Programme introuvable."}` |
| 502 | LLM en échec après les relances, ou réponse vide | `{"detail": "Le service de rédaction est momentanément indisponible. Veuillez réessayer."}` (détail technique dans les journaux) |
| 503 | Base OSEP injoignable, lecture refusée ou trop longue | `{"detail": "La base OSEP est momentanément injoignable. Veuillez réessayer."}` |
| 504 | Délai total `TOTAL_TIMEOUT_S` dépassé | `{"detail": "La rédaction a pris trop de temps. Veuillez réessayer."}` |

## Sécurité

- Base OSEP en **lecture seule** : utilisateur limité à SELECT, requêtes paramétrées, adresse privée obligatoire.
  Les erreurs de la base ne journalisent que leur type (le message peut citer des valeurs).
- Les données sont placées dans des blocs `<balise>…</balise>` ; toute balise fermante du même nom dans une donnée
  est neutralisée (`<\/balise>`), et le prompt système précise que ces blocs sont des données, jamais des consignes.
- La sortie du LLM (Markdown) est convertie en HTML puis nettoyée par liste blanche (nh3) : le HTML brut écrit par
  le modèle est retiré, pas interprété. Le service renvoie le Markdown et le HTML.
- Le LLM doit être sur une adresse privée (souveraineté des données) ; aucune redirection HTTP n'est suivie.

## Versions

- `prompt_version` (rapports, aujourd'hui `2`) et `format_version` (synthèse, aujourd'hui `3`) sont dans
  `prompts.py` : à incrémenter dès que les consignes ou les données envoyées au LLM changent.
