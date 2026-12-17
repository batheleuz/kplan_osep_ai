"""Lecture de la base OSEP sur un vrai MySQL (schéma et jeu de démonstration de `dev/`), dans un schéma de test
créé puis supprimé. Lancé seulement si `REPORTING_TEST_MYSQL_PASSWORD` est défini (mot de passe d'un utilisateur
qui peut créer un schéma, `root` du MySQL de dev) :

    REPORTING_TEST_MYSQL_PASSWORD=… uv run --package reporting pytest services/reporting/tests/test_repository.py
"""

import asyncio
import os
from datetime import date
from pathlib import Path

import pymysql
import pytest
from reporting.config import OsepDBSettings
from reporting.models import Budget
from reporting.repository import DatabaseError, OsepRepository

PASSWORD = os.environ.get("REPORTING_TEST_MYSQL_PASSWORD")
HOST = os.environ.get("REPORTING_TEST_MYSQL_HOST", "127.0.0.1")
USER = os.environ.get("REPORTING_TEST_MYSQL_USER", "root")
DATABASE = "reporting_test"
DEV = Path(__file__).parent.parent / "dev"
LABELS = {"in_progress": "En cours", "planned": "Planifié"}

pytestmark = pytest.mark.skipif(not PASSWORD, reason="REPORTING_TEST_MYSQL_PASSWORD non défini")


def statements(path: Path) -> list[str]:
    lines = [line for line in path.read_text().splitlines() if not line.lstrip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";\n") if s.strip()]


@pytest.fixture(scope="module")
def database():
    conn = pymysql.connect(host=HOST, user=USER, password=PASSWORD, autocommit=True)
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
        cur.execute(f"CREATE DATABASE {DATABASE} CHARACTER SET utf8mb4")
        cur.execute(f"USE {DATABASE}")
        for sql in statements(DEV / "osep_schema.sql") + statements(DEV / "osep_demo_data.sql"):
            cur.execute(sql)
    yield
    with conn.cursor() as cur:
        cur.execute(f"DROP DATABASE {DATABASE}")
    conn.close()


def read(method: str, entity_id: int, **settings):
    async def run():
        config = OsepDBSettings(host=HOST, username=USER, password=PASSWORD, database=DATABASE, **settings)
        repo = OsepRepository(config, LABELS, "XOF")
        await repo.open()
        try:
            return await getattr(repo, method)(entity_id)
        finally:
            await repo.close()

    return asyncio.run(run())


@pytest.mark.usefixtures("database")
def test_projet():
    p = read("project", 42)
    assert (p.name, p.acronym, p.status, p.progress, p.currency) == (
        "Programme national de connectivité rurale", "PNCR", "En cours", 40.0, "XOF",
    )
    assert (p.start_date, p.end_date) == (date(2026, 1, 1), date(2026, 12, 31))
    # lignes supprimées, écritures supprimées, sans allocation ou d'une allocation supprimée : ignorées
    assert p.budget == Budget(allocated=1_000_000_000, committed=1_050_000_000, disbursed=200_000_000)
    assert p.budget.remaining == -50_000_000
    assert [(c.name, c.status, c.progress, c.budget) for c in p.components] == [
        ("Infrastructures réseau", "En cours", 35.0, 700_000_000.0),
        ("Formation des opérateurs", "Planifié", None, 300_000_000.0),
    ]


@pytest.mark.usefixtures("database")
def test_projet_sans_ligne_sans_programme_et_supprime():
    assert read("project", 43).budget is None  # aucune ligne : pas un budget à 0
    cdn = read("project", 45)
    assert cdn.currency == "XOF" and cdn.budget == Budget(2_000_000_000, 1_800_000_000, 1_700_000_000)
    assert read("project", 44) is None
    assert read("project", 999) is None


@pytest.mark.usefixtures("database")
def test_programme():
    pg = read("program", 1)
    assert (pg.name, pg.acronym, pg.currency, pg.allocated_budget) == (
        "Programme Sénégal Numérique", "PSN", "XOF", 8_500_000_000,
    )
    # ses propres lignes seulement, pas celles de ses projets
    assert (pg.total_budget, pg.committed_budget, pg.disbursed_budget, pg.remaining_budget) == (
        9_000_000_000, 5_100_000_000, 3_200_000_000, 3_900_000_000,
    )
    assert [p.id for p in pg.projects] == [42, 43]  # projet supprimé exclu
    assert pg.projects[0].budget == Budget(1_000_000_000, 1_050_000_000, 200_000_000)
    assert pg.projects[1].budget is None and pg.projects[1].status == "Planifié"
    assert pg.global_progression == 20.0  # (40 + 0) / 2
    assert read("program", 999) is None


def test_base_injoignable():
    with pytest.raises(DatabaseError):
        read("project", 42, port=1, connect_timeout_s=1)
