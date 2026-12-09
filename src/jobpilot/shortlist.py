"""Step 4 service: rank stored vacancies against the personas.

`score.py` knows how to judge one vacancy; this module knows where vacancies
come from (cluster primaries), how to filter them (hard filters first, then the
score threshold) and how to order them. The CLI only renders the result.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlmodel import Session, select

from jobpilot.config import Settings
from jobpilot.db.models import Vacancy, VacancyCluster
from jobpilot.normalize.score import Match, best, evaluate


@dataclass(slots=True)
class Ranked:
    vacancy: Vacancy
    matches: list[Match]
    top: Match | None


def rules(settings: Settings) -> tuple[list[dict], dict]:
    """(personas, filters) from `config/`; the only place the CLI reads YAML."""
    personas = (settings.load_yaml("profile.yml") or {}).get("personas") or []
    return personas, settings.load_yaml("filters.yml")


def rank(
    vacancies: list[Vacancy],
    settings: Settings,
    *,
    persona: str | None = None,
    now: datetime | None = None,
) -> list[Ranked]:
    personas, filters = rules(settings)
    if persona and not any(item.get("id") == persona for item in personas):
        known = ", ".join(str(item.get("id")) for item in personas)
        raise ValueError(f"unknown persona {persona!r}; known: {known}")
    now = now or datetime.now(UTC)

    ranked: list[Ranked] = []
    for vacancy in vacancies:
        matches = evaluate(vacancy, personas, filters, now=now, persona=persona)
        ranked.append(Ranked(vacancy=vacancy, matches=matches, top=best(matches, personas)))
    return ranked


def shortlist(
    session: Session,
    settings: Settings,
    *,
    limit: int = 10,
    min_score: float = 0.0,
    persona: str | None = None,
    include_archived: bool = False,
    now: datetime | None = None,
) -> list[Ranked]:
    """Primaries that pass every hard filter, best score first."""
    stmt = select(Vacancy).join(VacancyCluster, Vacancy.id == VacancyCluster.primary_id)
    if not include_archived:
        stmt = stmt.where(Vacancy.is_active.is_not(False))
    vacancies = list(session.exec(stmt).all())

    ranked = rank(vacancies, settings, persona=persona, now=now)
    selected = [item for item in ranked if item.top is not None and item.top.score >= min_score]
    selected.sort(key=_sort_key, reverse=True)
    return selected[:limit]


def _sort_key(item: Ranked) -> tuple[float, float]:
    published = item.vacancy.published_at or item.vacancy.fetched_at
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    return (item.top.score if item.top else 0.0, published.timestamp())
