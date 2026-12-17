"""Points d'attention : règles déterministes, sans LLM (le code calcule, le LLM rédige)."""

from datetime import date
from decimal import Decimal

from reporting.config import AmountSettings, AttentionSettings
from reporting.formatting import NBSP, format_amount, format_percent_int
from reporting.models import Project
from reporting.schemas import (
    AttentionPoint,
    Counts,
    Digest,
    DigestGroup,
    DigestItem,
    Entity,
    Severity,
    SeverityCounts,
    WarningType,
)

SEVERITY_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}
UNKNOWN_PROGRESS = "avancement non renseigné"


def time_ratio(start: date | None, end: date | None, today: date) -> float | None:
    """Part du temps écoulé (%), bornée entre 0 et 100 ; `None` si une date manque ou si fin ≤ début."""
    if start is None or end is None or end <= start:
        return None
    ratio = (today - start).days / (end - start).days * 100
    return min(100.0, max(0.0, ratio))


def project_points(
    project: Project, today: date, rules: AttentionSettings, amounts: AmountSettings, *, with_entity: bool = True
) -> list[AttentionPoint]:
    """Points d'un projet, dans l'ordre des règles. Un avancement absent compte comme 0 dans les calculs, mais
    s'écrit « avancement non renseigné », jamais « 0 % »."""
    unknown = project.progress is None
    progress = project.progress or 0.0
    elapsed = time_ratio(project.start_date, project.end_date, today)
    entity = Entity(id=project.id, name=project.name, acronym=project.acronym) if with_entity else None
    points: list[AttentionPoint] = []

    def add(severity: Severity, kind: WarningType, label: str) -> None:
        points.append(
            AttentionPoint(severity=severity, type=kind, label=label, entity=entity, progress_unknown=unknown)
        )

    if project.end_date is not None and project.end_date < today and progress < rules.overdue_progress:
        add(
            Severity.HIGH,
            WarningType.SCHEDULE_OVERDUE,
            f"Échéance dépassée, {UNKNOWN_PROGRESS}" if unknown
            else f"Échéance dépassée, avancement {format_percent_int(progress)}",
        )
    elif elapsed is not None and elapsed - progress >= rules.behind_gap:
        done = UNKNOWN_PROGRESS if unknown else f"{format_percent_int(progress)} réalisé"
        add(
            Severity.MEDIUM,
            WarningType.SCHEDULE_BEHIND,
            f"Avancement en retard : {done} pour {format_percent_int(elapsed)} du temps écoulé",
        )

    budget = project.budget
    if budget is not None and budget.allocated > 0:
        # En décimal : 400 000 000 × 1,001 vaut 400 399 999,99999994 en flottant
        if Decimal(budget.committed) > Decimal(budget.allocated) * Decimal(str(rules.overcommit_factor)):
            add(
                Severity.HIGH,
                WarningType.BUDGET_OVERCOMMIT,
                f"Sur-engagement budgétaire : engagé ({format_amount(budget.committed, project.currency, amounts)}) "
                f"> alloué ({format_amount(budget.allocated, project.currency, amounts)})",
            )
        disbursed = budget.disbursed / budget.allocated * 100
        if elapsed is not None and elapsed - disbursed >= rules.underspend_gap:
            add(
                Severity.MEDIUM,
                WarningType.BUDGET_UNDERSPEND,
                f"Décaissement en retard : {format_percent_int(disbursed)} décaissé pour "
                f"{format_percent_int(elapsed)} du temps écoulé",
            )
    return points


def sort_points(points: list[AttentionPoint]) -> list[AttentionPoint]:
    """Tri stable par sévérité (high, medium, low) : l'ordre des projets et des règles est conservé à sévérité égale."""
    return sorted(points, key=lambda p: SEVERITY_ORDER[p.severity])


def all_points(
    projects: list[Project], today: date, rules: AttentionSettings, amounts: AmountSettings
) -> list[AttentionPoint]:
    return sort_points([point for p in projects for point in project_points(p, today, rules, amounts)])


def count_points(points: list[AttentionPoint]) -> Counts:
    by_severity = SeverityCounts()
    for point in points:
        setattr(by_severity, point.severity.value, getattr(by_severity, point.severity.value) + 1)
    concerned = {p.entity.id for p in points if p.entity is not None}
    return Counts(total=len(points), by_severity=by_severity, projects_concerned=len(concerned))


def _points(value: float) -> str:
    return f"{value:g}".replace(".", ",")


def digest(points: list[AttentionPoint], rules: AttentionSettings) -> Digest:
    """Regroupement par type (sans LLM), dans l'ordre d'affichage ; groupes vides omis."""
    headings = [
        (WarningType.SCHEDULE_OVERDUE, "Échéance dépassée",
         f"Date de fin passée et avancement inférieur à 100{NBSP}%."),
        (WarningType.BUDGET_OVERCOMMIT, "Sur-engagement budgétaire", "Montant engagé supérieur au budget alloué."),
        (WarningType.SCHEDULE_BEHIND, "Avancement en retard",
         f"Au moins {_points(rules.behind_gap)} points d'écart entre le temps écoulé et l'avancement."),
        (WarningType.BUDGET_UNDERSPEND, "Décaissement en retard",
         f"Au moins {_points(rules.underspend_gap)} points d'écart entre le temps écoulé et le décaissement."),
    ]
    groups = []
    for kind, title, explanation in headings:
        items = [
            DigestItem(id=p.entity.id, acronym=p.entity.acronym, name=p.entity.name, label=p.label)
            for p in points
            if p.type == kind and p.entity is not None
        ]
        if items:
            groups.append(DigestGroup(type=kind, title=title, explanation=explanation, items=items))
    return Digest(groups=groups)
