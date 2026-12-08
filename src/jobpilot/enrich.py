"""Step 3.5: enrich collected vacancies from the hh vacancy page.

Discovery stays cheap and wide (RSS/JSON answers *which* postings exist), the
enrichment stays narrow and polite (one request per cluster, one page every two
seconds by default): skills, grade, deadline, employment type and archive state.

Selection happens before any network call, so it can be decided offline: the
cheap score below only orders candidates, it is not the step 4 scoring.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from jobpilot.config import Settings
from jobpilot.db.models import Vacancy, VacancyCluster
from jobpilot.db.session import session_scope
from jobpilot.sources.hh_page import HhPage, fetch_hh_page, hh_id_from


@dataclass(slots=True)
class Candidate:
    vacancy_id: int
    cluster_id: int
    hh_id: str
    title: str
    company: str | None
    score: int


@dataclass(slots=True)
class Outcome:
    hh_id: str
    title: str
    skills: int = 0
    experience: str | None = None
    is_active: bool = True
    seconds: float = 0.0
    score: int = 0
    error: str | None = None


def passes_coarse_filters(vacancy: Vacancy, filters: dict) -> bool:
    """A cheap subset of `config/filters.yml`: enough to pick what to enrich."""
    title = (vacancy.title or "").lower()
    blob = f"{vacancy.title or ''} {vacancy.description or ''}".lower()
    seniority = filters.get("seniority") or {}
    for word in seniority.get("exclude_titles") or []:
        if word.lower() in title:
            allow = seniority.get("allow_junior_if") or {}
            floor = allow.get("salary_min")
            if not (floor and vacancy.salary_from and vacancy.salary_from >= floor):
                return False
    for pattern in filters.get("scam_patterns") or []:
        if pattern.lower() in blob:
            return False
    locations = filters.get("locations") or {}
    cities = [city.lower() for city in locations.get("cities_allow") or []]
    if cities and vacancy.city and vacancy.city.lower() not in cities:
        return vacancy.work_format == "remote"
    return True


def coarse_score(vacancy: Vacancy, personas: list[dict], filters: dict) -> int:
    text = f"{vacancy.title or ''} {vacancy.company or ''}".lower()
    score = 0
    for persona in personas:
        for title in persona.get("target_titles") or []:
            tokens = [token for token in title.lower().split() if token]
            if tokens and all(token in text for token in tokens):
                score += 3
                break
        tags = (persona.get("must_have") or []) + (persona.get("nice_have") or [])
        score += sum(1 for tag in tags if tag.lower() in text)
    if vacancy.salary_from or vacancy.salary_to:
        score += 1
    if vacancy.work_format == "remote":
        score += 1
    home = ((filters.get("locations") or {}).get("home_city") or "").lower()
    if home and home in (vacancy.city or "").lower():
        score += 2
    return score


def hh_ids_by_cluster(session: Session) -> dict[int, str]:
    """One hh id per cluster, taken from a member url or a bare external id."""
    mapping: dict[int, str] = {}
    for vacancy in session.exec(select(Vacancy)).all():
        if vacancy.cluster_id is None:
            continue
        found = hh_id_from(vacancy.url)
        if found is None and vacancy.source.startswith("hh_"):
            found = hh_id_from(vacancy.external_id)
        if found and vacancy.cluster_id not in mapping:
            mapping[vacancy.cluster_id] = found
    return mapping


def find_candidates(
    session: Session,
    settings: Settings,
    *,
    limit: int,
    include_enriched: bool = False,
    only_ids: list[str] | None = None,
) -> list[Candidate]:
    filters = settings.load_yaml("filters.yml")
    personas = (settings.load_yaml("profile.yml") or {}).get("personas") or []
    by_cluster = hh_ids_by_cluster(session)

    stmt = select(Vacancy).join(VacancyCluster, Vacancy.id == VacancyCluster.primary_id)
    if not include_enriched and not only_ids:
        stmt = stmt.where(Vacancy.enriched_at.is_(None))

    wanted = set(only_ids or [])
    candidates: list[Candidate] = []
    for vacancy in session.exec(stmt).all():
        if vacancy.cluster_id is None or vacancy.id is None:
            continue
        hh_id = by_cluster.get(vacancy.cluster_id)
        if hh_id is None:
            continue
        if wanted and hh_id not in wanted:
            continue
        if not only_ids and not passes_coarse_filters(vacancy, filters):
            continue
        candidates.append(
            Candidate(
                vacancy_id=vacancy.id,
                cluster_id=vacancy.cluster_id,
                hh_id=hh_id,
                title=vacancy.title,
                company=vacancy.company,
                score=coarse_score(vacancy, personas, filters),
            )
        )

    candidates.sort(key=lambda item: (-item.score, -item.vacancy_id))
    return candidates[:limit]


def apply_page(vacancy: Vacancy, page: HhPage, *, now: datetime | None = None) -> Vacancy:
    """Merge the parsed page into the row the feed displays."""
    vacancy.is_active = page.is_active
    vacancy.enriched_at = now or datetime.now(UTC)
    vacancy.enriched = page.to_json()
    if page.skills:
        vacancy.skills = json.dumps(page.skills, ensure_ascii=False)
    if page.valid_through:
        vacancy.valid_through = page.valid_through
    if page.employment_type:
        vacancy.employment_type = page.employment_type
    if page.salary_gross is not None:
        vacancy.salary_gross = page.salary_gross
    if page.description and len(page.description) > len(vacancy.description or ""):
        vacancy.description = page.description
    if page.salary_from or page.salary_to:
        vacancy.salary_from = page.salary_from or vacancy.salary_from
        vacancy.salary_to = page.salary_to or vacancy.salary_to
        vacancy.currency = page.currency or vacancy.currency
    if page.experience:
        vacancy.experience = page.experience
    if page.company and not vacancy.company:
        vacancy.company = page.company
    if page.city and not vacancy.city:
        vacancy.city = page.city
    if page.published_at and not vacancy.published_at:
        vacancy.published_at = page.published_at
    return vacancy


def run(
    settings: Settings,
    *,
    limit: int | None = None,
    include_enriched: bool = False,
    only_ids: list[str] | None = None,
    rps: float | None = None,
    dry_run: bool = False,
    engine: Engine | None = None,
    client: httpx.Client | None = None,
    pause: bool = True,
) -> list[Outcome]:
    """Enrich up to `limit` clusters; returns one outcome per requested page."""
    if engine is None:
        raise ValueError("engine is required")
    top = limit or settings.enrich_top
    rate = rps or settings.enrich_rps
    delay = 1.0 / rate if rate > 0 else 0.0

    with session_scope(engine) as session:
        candidates = find_candidates(
            session,
            settings,
            limit=top,
            include_enriched=include_enriched,
            only_ids=only_ids,
        )

    outcomes: list[Outcome] = []
    if dry_run:
        return [
            Outcome(hh_id=item.hh_id, title=item.title, score=item.score)
            for item in candidates
        ]

    own_client = client is None
    http = client or httpx.Client(timeout=settings.http_timeout, follow_redirects=True)
    blocked = False
    try:
        for index, item in enumerate(candidates):
            started = time.monotonic()
            outcome = Outcome(hh_id=item.hh_id, title=item.title)
            try:
                page = fetch_hh_page(http, item.hh_id, settings.user_agent)
                with session_scope(engine) as session:
                    vacancy = session.get(Vacancy, item.vacancy_id)
                    if vacancy is None:
                        outcome.error = "vacancy disappeared"
                    else:
                        apply_page(vacancy, page)
                        session.add(vacancy)
                        outcome.skills = len(page.skills)
                        outcome.experience = page.experience
                        outcome.is_active = page.is_active
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                outcome.error = f"HTTP {status}"
                outcomes.append(outcome)
                if status in (403, 429):
                    # hh rate-limits sustained crawling: stop instead of hammering
                    blocked = True
                    break
                outcome.seconds = time.monotonic() - started
                continue
            except Exception as exc:  # noqa: BLE001 - one page must not stop the run
                outcome.error = f"{type(exc).__name__}: {exc}"[:120]
            outcome.seconds = time.monotonic() - started
            outcomes.append(outcome)
            if pause and delay and index + 1 < len(candidates):
                time.sleep(delay + random.uniform(0, 0.25))
    finally:
        if own_client:
            http.close()
    if blocked:
        outcomes.append(Outcome(hh_id="-", title="stopped early: hh rate-limited this run"))
    return outcomes

