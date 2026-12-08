from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from sqlmodel import select

from jobpilot import enrich
from jobpilot.config import Settings
from jobpilot.db import Vacancy, init_db, make_engine
from jobpilot.db.session import session_scope
from jobpilot.normalize.dedupe import insert_vacancy
from jobpilot.sources.base import RawVacancy

FIXTURES = Path(__file__).parent / "fixtures"
LIVE = (FIXTURES / "hh_page.html").read_text(encoding="utf-8")
ARCHIVED = (FIXTURES / "hh_page_archived.html").read_text(encoding="utf-8")


def raw(external_id: str = "139600856", source: str = "hh_ekb_python") -> RawVacancy:
    return RawVacancy(
        source=source,
        external_id=external_id,
        url=f"https://hh.ru/vacancy/{external_id}",
        title="Middle Fullstack-разработчик (AI-агенты и веб-приложения)",
        company="Neowise",
        description="Вакансия компании: Neowise Создана: 18.11.2026 Регион: Екатеринбург",
        city="Екатеринбург",
        salary_from=149400,
    )


@pytest.fixture()
def db(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'test.db'}"
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        insert_vacancy(session, raw(source="hh_ekb_python"), priority=15)
        insert_vacancy(session, raw(source="hh_remote_python"), priority=15)
    return engine, url


@pytest.fixture()
def db_two(tmp_path: Path):
    """Two clusters: the 404-skip test needs a second candidate to continue with."""
    url = f"sqlite:///{tmp_path / 'two.db'}"
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        insert_vacancy(session, raw(source="hh_ekb_python"), priority=15)
        insert_vacancy(session, raw(source="hh_remote_python"), priority=15)
        insert_vacancy(
            session,
            RawVacancy(
                source="hh_ekb_python",
                external_id="139536195",
                url="https://hh.ru/vacancy/139536195",
                title="Backend-разработчик (Python, FastAPI)",
                company="Совсем другая компания",
                description="Совсем другая вакансия",
                city="Екатеринбург",
            ),
            priority=15,
        )
    return engine, url


def handler(body: str):
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "hh.ru"
        assert "/vacancy/" in request.url.path
        return httpx.Response(200, content=body, headers={"content-type": "text/html"})

    return respond


def test_same_vacancy_from_two_feeds_is_one_candidate(db) -> None:
    engine, _ = db
    settings = Settings()
    with session_scope(engine) as session:
        candidates = enrich.find_candidates(session, settings, limit=10)
    assert [c.hh_id for c in candidates] == ["139600856"]
    assert candidates[0].cluster_id is not None


def test_enrichment_writes_page_fields_to_the_primary(db) -> None:
    engine, _ = db
    client = httpx.Client(transport=httpx.MockTransport(handler(LIVE)))
    outcomes = enrich.run(
        Settings(), engine=engine, limit=5, client=client, pause=False
    )
    assert [o.skills for o in outcomes] == [5]
    assert outcomes[0].experience == "middle"
    assert outcomes[0].is_active is True

    with session_scope(engine) as session:
        vacancy = session.exec(select(Vacancy).where(Vacancy.source == "hh_ekb_python")).one()
        assert vacancy.skill_list == ["JavaScript", "Git", "TypeScript", "Python", "SQL"]
        assert vacancy.is_active is True
        assert vacancy.experience == "middle"
        assert vacancy.employment_type == "Проект или разовое задание, Подработка"
        assert vacancy.salary_gross is True
        assert vacancy.valid_through is not None
        assert vacancy.enriched_at is not None
        assert json.loads(vacancy.enriched or "{}")["hh_id"] == "139600856"
        assert "Neowise создаёт AI-решения" in vacancy.description


def test_second_run_skips_enriched_clusters(db) -> None:
    engine, _ = db
    client = httpx.Client(transport=httpx.MockTransport(handler(LIVE)))
    enrich.run(Settings(), engine=engine, limit=5, client=client, pause=False)
    again = enrich.run(Settings(), engine=engine, limit=5, client=client, pause=False)
    assert again == []


def test_archived_page_marks_vacancy_inactive(db) -> None:
    engine, _ = db
    client = httpx.Client(transport=httpx.MockTransport(handler(ARCHIVED)))
    enrich.run(Settings(), engine=engine, limit=5, client=client, pause=False)
    with session_scope(engine) as session:
        vacancy = session.exec(select(Vacancy).where(Vacancy.source == "hh_ekb_python")).one()
        assert vacancy.is_active is False
        assert vacancy.salary_gross is False


def test_dry_run_makes_no_requests(db) -> None:
    engine, _ = db

    def boom(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("no network expected on --dry-run")

    client = httpx.Client(transport=httpx.MockTransport(boom))
    outcomes = enrich.run(
        Settings(), engine=engine, limit=5, client=client, dry_run=True, pause=False
    )
    assert outcomes and outcomes[0].score > 0


def test_http_403_stops_the_run_instead_of_hammering(db) -> None:
    engine, _ = db
    calls: list[str] = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(403, text="blocked")

    client = httpx.Client(transport=httpx.MockTransport(forbidden))
    outcomes = enrich.run(Settings(), engine=engine, limit=5, client=client, pause=False)

    assert len(calls) == 1, "must stop on the first 403"
    assert outcomes[-1].hh_id == "-"
    assert "rate-limited" in outcomes[-1].title
    assert outcomes[0].error == "HTTP 403"


def test_junior_without_salary_is_not_a_candidate(db_two) -> None:
    engine, _ = db_two
    with session_scope(engine) as session:
        titles = [c.title for c in enrich.find_candidates(session, Settings(), limit=10)]
    assert "Backend-разработчик (Python, FastAPI)" in titles

    with session_scope(engine) as session:
        insert_vacancy(
            session,
            RawVacancy(
                source="hh_ekb_python",
                external_id="999",
                url="https://hh.ru/vacancy/999",
                title="Junior Python-разработчик",
                company="Молодая компания",
                city="Екатеринбург",
            ),
            priority=15,
        )
        after = [c.title for c in enrich.find_candidates(session, Settings(), limit=10)]
    assert "Junior Python-разработчик" not in after


def test_http_404_is_skipped_but_the_run_continues(db_two) -> None:
    engine, _ = db_two
    calls: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(404)
        return httpx.Response(200, content=LIVE)

    client = httpx.Client(transport=httpx.MockTransport(respond))
    with session_scope(engine) as session:
        candidates = enrich.find_candidates(session, Settings(), limit=5)
    assert len(candidates) == 2, "test needs two candidates"
    enrich.run(Settings(), engine=engine, limit=5, client=client, pause=False)
    assert len(calls) == 2
