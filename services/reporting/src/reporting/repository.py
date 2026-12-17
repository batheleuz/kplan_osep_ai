"""Lecture de la base de l'application OSEP (lecture seule : utilisateur limité à SELECT). Le service n'écrit rien.

Tables lues : `project`, `component`, `program`, `budget_line`, `budget_allocation`, `budget_log` (lignes supprimées,
`deleted_at` non nul, toujours exclues). Exécution budgétaire d'une ligne :
- alloué = `budget_line.allocated_budget` ;
- engagé = Σ `budget_log.amount` de type `commitment` rattachés à une allocation de la ligne ;
- décaissé = même chose avec le type `disbursement` ;
- restant = alloué − engagé.
Un projet additionne ses lignes (`budget_line.project_id`), un programme les siennes (`budget_line.program_id`, sans
celles de ses projets).

Section `OSEP_DB__*` (`OsepDBSettings`). Adresse privée obligatoire. Chaque lecture est bornée par
`query_timeout_s` ; une connexion qui a connu une erreur n'est jamais remise dans le pool.
"""

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import aiomysql
import pymysql

from reporting.config import OsepDBSettings
from reporting.models import Budget, Component, Program, Project, ProjectDetail
from reporting.sovereignty import assert_local_endpoint

logger = logging.getLogger(__name__)


class DatabaseError(Exception):
    """Base OSEP injoignable, lecture trop longue ou refusée (message sans donnée)."""


# Une ligne par ligne budgétaire : les jointures sont agrégées par ligne, l'alloué n'est donc jamais multiplié
_BUDGET_LINES = """
SELECT bl.{owner} AS owner_id, bl.allocated_budget AS allocated,
       COALESCE(SUM(CASE WHEN lg.type = 'commitment' THEN lg.amount END), 0) AS committed,
       COALESCE(SUM(CASE WHEN lg.type = 'disbursement' THEN lg.amount END), 0) AS disbursed
FROM budget_line bl
LEFT JOIN budget_allocation ba ON ba.budget_line_id = bl.id AND ba.deleted_at IS NULL
LEFT JOIN budget_log lg ON lg.budget_allocation_id = ba.id AND lg.deleted_at IS NULL
WHERE bl.deleted_at IS NULL AND bl.{owner} IN ({placeholders})
GROUP BY bl.id, bl.{owner}, bl.allocated_budget
"""
_PROJECT = """
SELECT p.id, p.name, p.acronym, p.description, p.status, p.start_date, p.end_date, p.progress,
       COALESCE(NULLIF(p.currency, ''), pg.currency) AS currency
FROM project p LEFT JOIN program pg ON pg.id = p.program_id
WHERE p.id = %s AND p.deleted_at IS NULL
"""
_COMPONENTS = """
SELECT name, acronym, status, progress, budget, start_date, end_date
FROM component
WHERE project_id = %s AND deleted_at IS NULL
ORDER BY start_date IS NULL, start_date, id
"""
_PROGRAM = """
SELECT id, name, acronym, description, currency, allocated_budget
FROM program
WHERE id = %s AND deleted_at IS NULL
"""
_PROGRAM_PROJECTS = """
SELECT id, name, acronym, status, start_date, end_date, progress, NULLIF(currency, '') AS currency
FROM project
WHERE program_id = %s AND deleted_at IS NULL
ORDER BY id
"""


def _float(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def _budget_lines(owner: str, ids: Sequence[int]) -> str:
    """Requête des lignes budgétaires de projets (`project_id`) ou d'un programme (`program_id`), un `%s` par id."""
    return _BUDGET_LINES.format(owner=owner, placeholders=", ".join(["%s"] * len(ids)))


def _budgets(rows: Sequence[dict[str, Any]]) -> dict[int, Budget]:
    """Totaux par propriétaire (projet ou programme) ; absent : aucune ligne."""
    totals: dict[int, list[int]] = {}
    for row in rows:
        total = totals.setdefault(row["owner_id"], [0, 0, 0])
        total[0] += int(row["allocated"])
        total[1] += int(row["committed"])
        total[2] += int(row["disbursed"])
    return {owner: Budget(*values) for owner, values in totals.items()}


class OsepRepository:
    def __init__(self, settings: OsepDBSettings, status_labels: dict[str, str], default_currency: str):
        self._settings = settings
        self._labels = status_labels
        self._currency = default_currency
        self._pool: aiomysql.Pool | None = None

    async def open(self) -> None:
        """Pool de connexions (aucune ouverte d'avance). Lève SovereigntyError si l'hôte est public."""
        s = self._settings
        assert_local_endpoint(f"mysql://{s.host}")
        self._pool = await aiomysql.create_pool(
            host=s.host, port=s.port, user=s.username, password=s.password.get_secret_value(), db=s.database,
            ssl=ssl.create_default_context() if s.tls else None, connect_timeout=s.connect_timeout_s,
            minsize=0, maxsize=s.pool_size, charset="utf8mb4", autocommit=True, pool_recycle=3600,
            cursorclass=aiomysql.DictCursor, init_command="SET time_zone = '+00:00'",
        )

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()

    @asynccontextmanager
    async def _cursor(self) -> AsyncIterator[aiomysql.DictCursor]:
        """Curseur d'une connexion du pool, fermée (jamais réutilisée) si une exception sort du bloc."""
        if self._pool is None:
            raise DatabaseError("pool non ouvert")
        conn = await self._pool.acquire()
        try:
            async with conn.cursor() as cursor:
                yield cursor
        except BaseException:
            conn.close()
            raise
        finally:
            self._pool.release(conn)

    async def _run(self, reader, *args):
        try:
            return await asyncio.wait_for(reader(*args), self._settings.query_timeout_s)
        except TimeoutError:
            raise DatabaseError(f"lecture interrompue après {self._settings.query_timeout_s:.0f} s") from None
        except (pymysql.MySQLError, OSError) as e:
            raise DatabaseError(type(e).__name__) from None  # sans le message : il peut citer des valeurs

    def _status(self, value: str | None) -> str | None:
        if not value:
            return None
        return self._labels.get(value, value)

    async def project(self, project_id: int) -> ProjectDetail | None:
        """Projet, ses composantes et son exécution budgétaire ; None s'il n'existe pas (ou est supprimé)."""
        return await self._run(self._read_project, project_id)

    async def program(self, program_id: int) -> Program | None:
        """Programme, son budget et ses projets (avec leur budget) ; None s'il n'existe pas (ou est supprimé)."""
        return await self._run(self._read_program, program_id)

    async def _read_project(self, project_id: int) -> ProjectDetail | None:
        async with self._cursor() as cur:
            await cur.execute(_PROJECT, (project_id,))
            row = await cur.fetchone()
            if row is None:
                return None
            await cur.execute(_COMPONENTS, (project_id,))
            components = await cur.fetchall()
            await cur.execute(_budget_lines("project_id", [project_id]), (project_id,))
            budget = _budgets(await cur.fetchall()).get(project_id)
        return ProjectDetail(
            id=row["id"], name=row["name"], acronym=row["acronym"], status=self._status(row["status"]),
            start_date=row["start_date"], end_date=row["end_date"], progress=_float(row["progress"]),
            currency=row["currency"] or self._currency, budget=budget, description=row["description"],
            components=[
                Component(
                    name=c["name"], acronym=c["acronym"], status=self._status(c["status"]),
                    progress=_float(c["progress"]), budget=_float(c["budget"]),
                    start_date=c["start_date"], end_date=c["end_date"],
                )
                for c in components
            ],
        )

    async def _read_program(self, program_id: int) -> Program | None:
        async with self._cursor() as cur:
            await cur.execute(_PROGRAM, (program_id,))
            row = await cur.fetchone()
            if row is None:
                return None
            await cur.execute(_budget_lines("program_id", [program_id]), (program_id,))
            own = _budgets(await cur.fetchall()).get(program_id, Budget(0, 0, 0))
            await cur.execute(_PROGRAM_PROJECTS, (program_id,))
            projects = await cur.fetchall()
            budgets: dict[int, Budget] = {}
            if projects:
                ids = [p["id"] for p in projects]
                await cur.execute(_budget_lines("project_id", ids), ids)
                budgets = _budgets(await cur.fetchall())
        currency = row["currency"] or self._currency
        return Program(
            id=row["id"], name=row["name"], acronym=row["acronym"], description=row["description"],
            currency=currency, allocated_budget=int(row["allocated_budget"]), total_budget=own.allocated,
            committed_budget=own.committed, disbursed_budget=own.disbursed,
            projects=[
                Project(
                    id=p["id"], name=p["name"], acronym=p["acronym"], status=self._status(p["status"]),
                    start_date=p["start_date"], end_date=p["end_date"], progress=_float(p["progress"]),
                    currency=p["currency"] or currency, budget=budgets.get(p["id"]),
                )
                for p in projects
            ],
        )
