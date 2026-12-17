"""Formats de l'API (entrées et sorties). L'appelant n'envoie que l'identifiant : le service lit les données dans la
base OSEP (`reporting.repository`) et calcule le reste."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field

Identifier = Annotated[int, Field(gt=0)]
Scope = Literal["project", "program"]


# --- Points d'attention ---


class Severity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class WarningType(StrEnum):
    SCHEDULE_OVERDUE = "schedule_overdue"
    SCHEDULE_BEHIND = "schedule_behind"
    BUDGET_OVERCOMMIT = "budget_overcommit"
    BUDGET_UNDERSPEND = "budget_underspend"


class Entity(BaseModel):
    type: Literal["project"] = "project"
    id: int
    name: str
    acronym: str | None = None


class AttentionPoint(BaseModel):
    severity: Severity
    type: WarningType
    label: str
    entity: Entity | None = None  # absent pour le rapport d'un projet (ses propres points)
    progress_unknown: bool = False


class SeverityCounts(BaseModel):
    high: int = 0
    medium: int = 0
    low: int = 0


class Counts(BaseModel):
    total: int
    by_severity: SeverityCounts
    projects_concerned: int


class DigestItem(BaseModel):
    id: int
    acronym: str | None = None
    name: str
    label: str


class DigestGroup(BaseModel):
    type: WarningType
    title: str
    explanation: str
    items: list[DigestItem]


class Digest(BaseModel):
    groups: list[DigestGroup]


class EntityRef(BaseModel):
    id: int
    name: str
    acronym: str | None = None


# --- Endpoint 1 : POST /v1/warnings ---


class WarningsRequest(BaseModel):
    id: Identifier  # projet


class WarningsResponse(BaseModel):
    entity: EntityRef
    warnings: list[AttentionPoint]
    counts: Counts
    digest: Digest
    computed_at: datetime


# --- Endpoint 2 : POST /v1/reports ---


class ReportType(StrEnum):
    EXECUTIVE_SUMMARY = "executive_summary"
    NARRATIVE_REPORT = "narrative_report"


class ReportRequest(BaseModel):
    type: ReportType
    scope: Scope
    id: Identifier  # projet ou programme, selon `scope`


class ReportResponse(BaseModel):
    type: ReportType
    scope: Scope
    entity: EntityRef
    markdown: str
    html: str
    warnings: list[AttentionPoint]
    generated_at: datetime
    model: str
    prompt_version: str


# --- Endpoint 3 : POST /v1/alerts/summary ---


class AlertsSummaryRequest(BaseModel):
    scope: Scope
    id: Identifier  # projet ou programme, selon `scope`


class AlertsSummaryResponse(BaseModel):
    scope: Scope
    entity: EntityRef
    summary_markdown: str
    summary_html: str
    counts: Counts
    digest: Digest
    format_version: int
    warnings_count: int
    generated_at: datetime
    model: str | None  # null : aucun point, synthèse fixe sans appel au LLM
