from datetime import date

from reporting.attention import all_points, count_points, digest, project_points, time_ratio
from reporting.config import AmountSettings, AttentionSettings
from reporting.formatting import NBSP
from reporting.models import Budget, Project

TODAY = date(2026, 7, 1)
RULES = AttentionSettings()
AMOUNTS = AmountSettings()


def projet(**champs) -> Project:
    """Projet de test ; dates au format ISO."""
    for key in ("start_date", "end_date"):
        if key in champs:
            champs[key] = date.fromisoformat(champs[key])
    defaults = {"id": 1, "name": "Projet A", "acronym": "PA", "status": None, "start_date": None, "end_date": None,
                "progress": None, "currency": "XOF", "budget": None}
    return Project(**(defaults | champs))


def points(p: Project):
    return project_points(p, TODAY, RULES, AMOUNTS)


def test_time_ratio():
    assert time_ratio(date(2026, 1, 1), date(2026, 12, 31), date(2026, 7, 2)) == 50.0
    assert time_ratio(date(2026, 1, 1), date(2026, 12, 31), date(2025, 1, 1)) == 0.0
    assert time_ratio(date(2026, 1, 1), date(2026, 2, 1), date(2027, 1, 1)) == 100.0
    assert time_ratio(None, date(2026, 2, 1), TODAY) is None
    assert time_ratio(date(2026, 2, 1), date(2026, 2, 1), TODAY) is None


def test_echeance_depassee():
    [p] = points(projet(start_date="2025-01-01", end_date="2026-06-30", progress=40))
    assert (p.severity, p.type) == ("high", "schedule_overdue")
    assert p.label == f"Échéance dépassée, avancement 40{NBSP}%"
    assert p.entity.model_dump() == {"type": "project", "id": 1, "name": "Projet A", "acronym": "PA"}
    assert p.progress_unknown is False


def test_echeance_depassee_avancement_non_renseigne():
    [p] = points(projet(end_date="2026-06-30"))
    assert p.label == "Échéance dépassée, avancement non renseigné"
    assert p.progress_unknown is True


def test_echeance_depassee_mais_termine():
    assert points(projet(start_date="2025-01-01", end_date="2026-06-30", progress=99.5)) == []
    assert points(projet(start_date="2025-01-01", end_date="2026-06-30", progress=99.4))[0].type == "schedule_overdue"


def test_retard_et_exclusion_mutuelle():
    # 50 % du temps écoulé, 25 % réalisé : retard (écart 25 ≥ 20)
    [p] = points(projet(start_date="2026-01-01", end_date="2026-12-31", progress=25))
    assert (p.severity, p.type) == ("medium", "schedule_behind")
    assert p.label == f"Avancement en retard : 25{NBSP}% réalisé pour 50{NBSP}% du temps écoulé"
    # échéance dépassée : pas de « retard » en plus
    assert [x.type for x in points(projet(start_date="2025-01-01", end_date="2026-01-01", progress=0))] == [
        "schedule_overdue"
    ]


def test_retard_avancement_non_renseigne_compte_zero():
    [p] = points(projet(start_date="2026-01-01", end_date="2026-12-31"))
    assert p.label == f"Avancement en retard : avancement non renseigné pour 50{NBSP}% du temps écoulé"
    assert " 0" + NBSP + "%" not in p.label


def test_ecart_sous_le_seuil():
    assert points(projet(start_date="2026-01-01", end_date="2026-12-31", progress=31)) == []


def test_sur_engagement():
    budget = Budget(allocated=400_000_000, committed=9_000_000_000, disbursed=400_000_000)
    [p] = points(projet(budget=budget))
    assert (p.severity, p.type) == ("high", "budget_overcommit")
    assert p.label == (
        "Sur-engagement budgétaire : engagé (9 000 000 000 F CFA (9,0 Md F CFA)) > "
        "alloué (400 000 000 F CFA (400,0 M F CFA))"
    )
    # tolérance de 0,1 %
    assert points(projet(budget=Budget(400_000_000, 400_400_000, 400_000_000))) == []
    assert points(projet(budget=Budget(400_000_000, 400_400_001, 400_000_000)))[0].type == "budget_overcommit"


def test_decaissement_en_retard():
    budget = Budget(allocated=1_000_000, committed=0, disbursed=100_000)
    pts = points(projet(start_date="2026-01-01", end_date="2026-12-31", progress=50, budget=budget))
    [p] = pts
    assert (p.severity, p.type) == ("medium", "budget_underspend")
    assert p.label == f"Décaissement en retard : 10{NBSP}% décaissé pour 50{NBSP}% du temps écoulé"


def test_budget_absent_ou_nul():
    assert points(projet(start_date="2026-01-01", end_date="2026-12-31", progress=50)) == []
    budget = Budget(allocated=0, committed=5, disbursed=0)
    assert points(projet(start_date="2026-01-01", end_date="2026-12-31", progress=50, budget=budget)) == []


def test_ordre_des_regles_et_tri_stable():
    budget = Budget(allocated=100, committed=200, disbursed=0)
    a = projet(id=1, start_date="2026-01-01", end_date="2026-12-31", progress=0, budget=budget)
    b = projet(id=2, name="Projet B", acronym=None, end_date="2026-01-01", progress=10)
    pts = all_points([a, b], TODAY, RULES, AMOUNTS)
    assert [(x.entity.id, x.type) for x in pts] == [
        (1, "budget_overcommit"), (2, "schedule_overdue"), (1, "schedule_behind"), (1, "budget_underspend"),
    ]


def test_sans_entite():
    [p] = project_points(projet(end_date="2026-01-01"), TODAY, RULES, AMOUNTS, with_entity=False)
    assert p.entity is None


def test_decomptes_et_digest():
    budget = Budget(allocated=100, committed=200, disbursed=0)
    a = projet(id=1, start_date="2026-01-01", end_date="2026-12-31", progress=0, budget=budget)
    b = projet(id=2, name="Projet B", end_date="2026-01-01", progress=10)
    pts = all_points([a, b], TODAY, RULES, AMOUNTS)
    counts = count_points(pts)
    assert counts.model_dump() == {
        "total": 4, "by_severity": {"high": 2, "medium": 2, "low": 0}, "projects_concerned": 2,
    }
    groups = digest(pts, RULES).groups
    assert [g.type for g in groups] == ["schedule_overdue", "budget_overcommit", "schedule_behind", "budget_underspend"]
    assert groups[0].title == "Échéance dépassée"
    assert groups[2].explanation == "Au moins 20 points d'écart entre le temps écoulé et l'avancement."
    assert groups[0].items[0].model_dump() == {
        "id": 2, "acronym": "PA", "name": "Projet B", "label": f"Échéance dépassée, avancement 10{NBSP}%",
    }


def test_digest_groupes_vides_omis_et_seuils():
    pts = all_points([projet(end_date="2026-01-01")], TODAY, RULES, AMOUNTS)
    assert [g.type for g in digest(pts, RULES).groups] == ["schedule_overdue"]
    rules = AttentionSettings(behind_gap=22.5)
    pts = all_points([projet(start_date="2026-01-01", end_date="2026-12-31")], TODAY, rules, AMOUNTS)
    assert digest(pts, rules).groups[0].explanation.startswith("Au moins 22,5 points")

