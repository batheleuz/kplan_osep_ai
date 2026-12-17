"""Données mises en forme pour le LLM et messages des trois rédactions. Tous les chiffres sont calculés ici : le
LLM ne reçoit que des montants, taux et dates déjà formatés.

- Projet : un bloc `<donnees_projet>` (le projet, ses composantes, son `execution_budgetaire` et ses
  `points_attention`).
- Programme : un bloc `<donnees_programme>` (le programme, son budget et ses projets), puis `<points_attention>`
  (points de ses projets, avec leur entité).
"""

from datetime import date
from typing import Any

from reporting.config import Settings
from reporting.formatting import clean_description, currency_label, format_amount, format_date, format_percent
from reporting.models import Budget, Component, Program, Project, ProjectDetail
from reporting.prompts import (
    MARKDOWN_RULE,
    NARRATIVE_FORMAT_RULE,
    TASK_ALERTS_SUMMARY,
    TASK_EXECUTIVE_SUMMARY,
    TASK_NARRATIVE_REPORT,
    block,
    system_prompt,
    to_json,
    user_message,
)
from reporting.schemas import AttentionPoint, ReportType

NO_BUDGET = "Aucune ligne budgétaire renseignée dans OSEP."
NO_POINTS_REPORT = "Aucun point d'attention détecté par OSEP."
NO_POINTS_SCOPE = "Aucun point d'attention détecté sur ce périmètre."
DOCUMENTS = {
    ReportType.EXECUTIVE_SUMMARY: "le résumé exécutif",
    ReportType.NARRATIVE_REPORT: "le brouillon de rapport narratif",
}


def _compact(data: dict[str, Any]) -> dict[str, Any]:
    """Retire les champs nuls (et les listes vides)."""
    return {k: v for k, v in data.items() if v is not None and v != []}


def _date(value: date | None) -> str | None:
    return format_date(value) if value else None


def _percent(value: float | None) -> str | None:
    return format_percent(value) if value is not None else None


def _amount(value: float | None, currency: str, settings: Settings) -> str | None:
    return format_amount(value, currency, settings.amounts) if value is not None else None


def budget_execution(budget: Budget | None, currency: str, settings: Settings) -> dict[str, Any] | str:
    """Bloc `execution_budgetaire` : montants formatés, taux seulement si l'alloué est positif. Sans ligne
    budgétaire, un texte (ce n'est pas un budget à 0)."""
    if budget is None:
        return NO_BUDGET
    positive = budget.allocated > 0
    return _compact({
        "devise": currency_label(currency),
        "alloue": _amount(budget.allocated, currency, settings),
        "engage": _amount(budget.committed, currency, settings),
        "decaisse": _amount(budget.disbursed, currency, settings),
        "restant": _amount(budget.remaining, currency, settings),
        "taux_engagement": format_percent(budget.committed / budget.allocated * 100) if positive else None,
        "taux_decaissement": format_percent(budget.disbursed / budget.allocated * 100) if positive else None,
    })


def _component(component: Component, currency: str, settings: Settings) -> dict[str, Any]:
    return _compact({
        "name": component.name,
        "acronym": component.acronym,
        "status": component.status,
        "progress": _percent(component.progress),
        "budget": _amount(component.budget, currency, settings),
        "start_date": _date(component.start_date),
        "end_date": _date(component.end_date),
    })


def point_data(point: AttentionPoint) -> dict[str, Any]:
    """Point d'attention tel que le LLM le reçoit (avec son entité, s'il en a une)."""
    data: dict[str, Any] = {"severity": point.severity.value, "type": point.type.value, "label": point.label}
    if point.entity is not None:
        data["entity"] = point.entity.model_dump(mode="json", exclude_none=True)
    if point.progress_unknown:
        data["avancement_non_renseigne"] = True
    return data


def _points(points: list[AttentionPoint]) -> list[dict[str, Any]] | str:
    return [point_data(p) for p in points] if points else NO_POINTS_REPORT


def project_data(project: ProjectDetail, points: list[AttentionPoint], settings: Settings) -> dict[str, Any]:
    currency = project.currency
    return _compact({
        "name": project.name,
        "acronym": project.acronym,
        "description": clean_description(project.description),
        "start_date": _date(project.start_date),
        "end_date": _date(project.end_date),
        "total_budget": _amount(project.budget.allocated, currency, settings) if project.budget else None,
        "status": project.status,
        "progress": _percent(project.progress),
        "currency": currency_label(currency),
        "components": [_component(c, currency, settings) for c in project.components],
        "execution_budgetaire": budget_execution(project.budget, currency, settings),
        "points_attention": _points(points),
    })


def _program_project(project: Project, settings: Settings) -> dict[str, Any]:
    return _compact({
        "name": project.name,
        "acronym": project.acronym,
        "status": project.status,
        "progress": _percent(project.progress),
        "total_budget": _amount(project.budget.allocated, project.currency, settings) if project.budget else None,
    })


def program_data(program: Program, settings: Settings) -> dict[str, Any]:
    currency = program.currency
    return _compact({
        "name": program.name,
        "acronym": program.acronym,
        "description": clean_description(program.description),
        "currency": currency_label(currency),
        "total_budget": _amount(program.total_budget, currency, settings),
        "allocated_budget": _amount(program.allocated_budget, currency, settings),
        "committed_budget": _amount(program.committed_budget, currency, settings),
        "disbursed_budget": _amount(program.disbursed_budget, currency, settings),
        "remaining_budget": _amount(program.remaining_budget, currency, settings),
        "global_progression": _percent(program.global_progression),
        "projects_count": len(program.projects),
        "projects": [_program_project(p, settings) for p in program.projects],
    })


def report_messages(
    kind: ReportType, entity: ProjectDetail | Program, points: list[AttentionPoint], settings: Settings, today: date
) -> tuple[str, str]:
    """Synthèse exécutive ou rapport narratif : un seul pipeline, seules la consigne et la forme changent."""
    if kind == ReportType.NARRATIVE_REPORT:
        system = system_prompt(settings.llm_persona, TASK_NARRATIVE_REPORT, NARRATIVE_FORMAT_RULE, today)
    else:
        system = system_prompt(settings.llm_persona, TASK_EXECUTIVE_SUMMARY, MARKDOWN_RULE, today)
    document = DOCUMENTS[kind]
    if isinstance(entity, Program):
        points_text = to_json(_points(points)) if points else NO_POINTS_REPORT
        blocks = [
            block("donnees_programme", to_json(program_data(entity, settings))),
            block("points_attention", points_text),
        ]
        request = f"Rédige {document} de ce programme à partir de ces données."
    else:
        blocks = [block("donnees_projet", to_json(project_data(entity, points, settings)))]
        request = f"Rédige {document} de ce projet à partir de ces données."
    return system, user_message(blocks, request)


def scope_label(entity: ProjectDetail | Program) -> str:
    """Périmètre de la synthèse des points d'attention : « Projet Nom (SIGLE) » ou « Programme Nom (SIGLE) »."""
    kind = "Programme" if isinstance(entity, Program) else "Projet"
    return f"{kind} {entity.name}" + (f" ({entity.acronym})" if entity.acronym else "")


def alerts_messages(label: str, points: list[AttentionPoint], settings: Settings, today: date) -> tuple[str, str]:
    """Synthèse des points d'attention d'un périmètre : décomptes sur la liste complète, détail des `MAX_POINTS`
    premiers (les plus sévères, la liste étant triée)."""
    by_severity: dict[str, int] = {}
    for point in points:
        by_severity[point.severity.value] = by_severity.get(point.severity.value, 0) + 1
    payload = {
        "nombre_points": len(points),
        "par_severite": by_severity,
        "projets_concernes": len({p.entity.id for p in points if p.entity is not None}),
        "points_non_transmis": max(0, len(points) - settings.max_points),
        "points": [point_data(p) for p in points[: settings.max_points]],
    }
    system = system_prompt(settings.llm_persona, TASK_ALERTS_SUMMARY, MARKDOWN_RULE, today)
    user = user_message(
        [block("perimetre", label), block("points_attention", to_json(payload))],
        "Rédige la synthèse de ces points d'attention.",
    )
    return system, user
