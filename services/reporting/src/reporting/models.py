"""Données d'un projet ou d'un programme telles que le service les lit dans la base OSEP (`reporting.repository`),
avant toute mise en forme. Montants entiers, dans la devise du projet ou du programme."""

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class Budget:
    """Totaux des lignes budgétaires (`None` à la place de l'objet si le projet n'a aucune ligne)."""

    allocated: int  # Σ budget_line.allocated_budget
    committed: int  # Σ budget_log de type commitment, rattachés à une allocation des lignes
    disbursed: int  # même chose, type disbursement

    @property
    def remaining(self) -> int:
        return self.allocated - self.committed  # alloué − engagé (négatif en cas de sur-engagement)


@dataclass(frozen=True)
class Project:
    id: int
    name: str
    acronym: str | None
    status: str | None  # libellé affiché (`STATUS_LABELS`), ou valeur de la base si elle n'y est pas
    start_date: date | None
    end_date: date | None
    progress: float | None  # None : avancement non saisi
    currency: str
    budget: Budget | None


@dataclass(frozen=True)
class Component:
    name: str
    acronym: str | None
    status: str | None
    progress: float | None
    budget: float | None  # component.budget
    start_date: date | None
    end_date: date | None


@dataclass(frozen=True)
class ProjectDetail(Project):
    description: str | None = None
    components: list[Component] = field(default_factory=list)


@dataclass(frozen=True)
class Program:
    """Budget du programme : ses propres lignes (budget_line.program_id), pas celles de ses projets."""

    id: int
    name: str
    acronym: str | None
    description: str | None
    currency: str
    allocated_budget: int  # program.allocated_budget : enveloppe déclarée
    total_budget: int  # Σ alloué des lignes du programme
    committed_budget: int
    disbursed_budget: int
    projects: list[Project]

    @property
    def remaining_budget(self) -> int:
        return self.total_budget - self.committed_budget

    @property
    def global_progression(self) -> float | None:
        """Moyenne de l'avancement des projets, un avancement absent comptant 0 ; None sans projet."""
        if not self.projects:
            return None
        return sum(p.progress or 0.0 for p in self.projects) / len(self.projects)
