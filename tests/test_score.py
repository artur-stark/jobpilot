from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from jobpilot.db.models import Vacancy
from jobpilot.normalize.score import Match, best, blockers, evaluate, skill_hit, title_hit

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

FILTERS = {
    "weights": {"skills": 0.45, "seniority": 0.25, "salary": 0.15, "format": 0.15},
    "salary": {"target_min": 150000, "target_max": 300000},
    "freshness": {"max_age_days": 45},
    "locations": {
        "home_city": "Екатеринбург",
        "cities_allow": ["Екатеринбург", "Москва"],
        "allow_remote_ru": True,
    },
    "seniority": {
        "target": ["middle"],
        "allow": ["junior", "middle", "senior"],
        "exclude_titles": ["junior", "intern", "trainee", "стажёр"],
        "allow_junior_if": {"salary_min": 90000, "company_whitelist": []},
    },
    "scam_patterns": ["вложить средства"],
    "agency_markers": ["кадровое агентство"],
}

PERSONAS = [
    {
        "id": "python_backend",
        "weight": 1.0,
        "target_titles": ["Python разработчик"],
        "must_have": ["python", "sql", "linux", "git"],
        "nice_have": ["fastapi", "docker", "postgresql"],
        "exclude": ["1С"],
    },
    {
        "id": "js_fullstack",
        "weight": 1.0,
        "target_titles": ["Fullstack разработчик"],
        "must_have": ["javascript", "typescript", "react", "git"],
        "nice_have": ["node"],
    },
]


def vacancy(**overrides) -> Vacancy:
    base = {
        "source": "hh_ekb_python",
        "external_id": "1",
        "url": "https://hh.ru/vacancy/1",
        "title": "Python-разработчик",
        "company": "Neowise",
        "city": "Екатеринбург",
        "work_format": "remote",
        "experience": "middle",
        "currency": "RUB",
        "fingerprint": "fp",
        "published_at": NOW - timedelta(days=2),
        "enriched_at": NOW,
    }
    base.update(overrides)
    return Vacancy(**base)


def python_match(v: Vacancy, filters: dict | None = None, personas=None):
    rules = FILTERS if filters is None else filters
    matches = evaluate(v, personas or PERSONAS, rules, now=NOW)
    assert matches, "expected at least one persona"
    return matches[0]


def test_skill_hit_is_word_bounded_and_alias_aware() -> None:
    assert skill_hit("js", "javascript, react") is True
    assert skill_hit("js", "json api") is False
    assert skill_hit("cpp", "c++ developer") is True
    assert skill_hit("c", "c# .net developer") is False
    assert skill_hit("c", "c/c++ and linux") is True
    assert skill_hit("postgresql", "postgres 16") is True
    assert skill_hit("python", "питон") is False  # no invented aliases


def test_skills_component_counts_must_and_nice() -> None:
    v = vacancy(
        skills=json.dumps(["Python", "SQL", "Linux", "Git", "FastAPI", "Docker"]),
        description="Стек: FastAPI, Docker, PostgreSQL",
    )
    match = python_match(v)
    # must 4/4 = 1.0 (weight 0.7), nice 3/3 = 1.0 (weight 0.3)
    assert match.parts["skills"] == pytest.approx(1.0)
    assert any("python" in reason for reason in match.reasons)

    v_partial = vacancy(skills=json.dumps(["Python", "Git"]), description="REST API")
    partial = python_match(v_partial)
    # must 2/4 = 0.5, nice 0/3 = 0
    assert partial.parts["skills"] == pytest.approx(0.35)
    assert any("нет обязательного" in gap and "sql" in gap for gap in partial.gaps)


def test_unenriched_vacancy_says_skills_are_missing() -> None:
    v = vacancy(enriched_at=None, skills=None)
    match = python_match(v)
    assert any("enrich" in gap for gap in match.gaps)


def test_seniority_distance_from_target() -> None:
    assert python_match(vacancy(experience="middle")).parts["seniority"] == 1.0
    junior = python_match(vacancy(experience="junior", salary_from=100000))
    assert junior.parts["seniority"] == 0.6
    assert python_match(vacancy(experience="lead")).parts["seniority"] == 0.25

    unknown = python_match(vacancy(experience=None))
    assert unknown.parts["seniority"] == 0.5
    assert "грейд не указан" in unknown.gaps

    above = python_match(vacancy(experience="senior"))
    assert any("выше целевого" in gap for gap in above.gaps)


def test_salary_net_gross_and_missing() -> None:
    net = python_match(vacancy(salary_from=200000))
    assert net.parts["salary"] == 1.0
    assert any("200 000 ₽ на руки" in reason for reason in net.reasons)

    gross = python_match(vacancy(salary_from=150000, salary_gross=True))
    assert gross.parts["salary"] == 0.7  # 130 500 net, between 120k and 150k
    assert any("130 500" in reason for reason in gross.reasons)
    assert any("чуть ниже ориентира" in gap for gap in gross.gaps)

    missing = python_match(vacancy(salary_from=None, salary_to=None))
    assert missing.parts["salary"] == 0.4
    assert "зарплата не указана" in missing.gaps

    foreign = python_match(vacancy(salary_from=3000, currency="USD"))
    assert foreign.parts["salary"] == 0.5
    assert any("валюта USD" in gap for gap in foreign.gaps)


def test_format_preferences() -> None:
    assert python_match(vacancy(work_format="remote")).parts["format"] == 1.0
    assert python_match(vacancy(work_format="hybrid")).parts["format"] == 0.8
    assert python_match(vacancy(work_format="office")).parts["format"] == 0.6
    outside = python_match(vacancy(work_format="office", city="Москва"))
    assert outside.parts["format"] == 0.1
    assert "офис вне домашнего города" in outside.gaps
    assert python_match(vacancy(work_format=None)).parts["format"] == 0.5


def test_blockers_catch_dead_postings() -> None:
    assert blockers(vacancy(is_active=False), FILTERS, now=NOW) == [
        "hh: вакансия в архиве"
    ]
    expired = vacancy(valid_through=NOW - timedelta(days=1))
    assert any("срок отклика истёк" in item for item in blockers(expired, FILTERS, now=NOW))

    stale = vacancy(published_at=NOW - timedelta(days=60))
    assert any("старше 45 дней" in item for item in blockers(stale, FILTERS, now=NOW))
    assert blockers(vacancy(), FILTERS, now=NOW) == []


def test_blockers_catch_scam_geo_and_grade() -> None:
    scam = vacancy(description="Просим вложить средства в обучение")
    assert any("скам-маркер" in item for item in blockers(scam, FILTERS, now=NOW))

    elsewhere = vacancy(city="Казань", work_format="office")
    assert any("вне cities_allow" in item for item in blockers(elsewhere, FILTERS, now=NOW))
    remote_elsewhere = vacancy(city="Казань", work_format="remote")
    assert blockers(remote_elsewhere, FILTERS, now=NOW) == []

    junior = vacancy(title="Junior Python-разработчик", salary_from=None)
    assert any("грейд: «junior»" in item for item in blockers(junior, FILTERS, now=NOW))
    paid_junior = vacancy(title="Junior Python-разработчик", salary_from=100000)
    assert blockers(paid_junior, FILTERS, now=NOW) == []

    intern = vacancy(experience="intern")
    assert any("вне allow" in item for item in blockers(intern, FILTERS, now=NOW))


def testtitle_hit_is_needed_for_full_skill_credit() -> None:
    strong = vacancy(
        title="QA automation engineer",
        description="python pytest git sql",
        skills=json.dumps(["Python", "SQL", "Git"]),
    )
    match = evaluate(strong, PERSONAS, FILTERS, now=NOW)[0]  # python_backend
    assert any("название не из целевых" in gap for gap in match.gaps)
    # must 3/4 = 0.75, nice 0, and the title penalty cuts it by 40%
    assert match.parts["skills"] == pytest.approx(0.315)

    named = vacancy(
        title="Python-разработчик",
        description="python sql git linux",
        skills=json.dumps(["Python", "SQL", "Git", "Linux"]),
    )
    good = evaluate(named, PERSONAS, FILTERS, now=NOW)[0]
    assert good.parts["skills"] == pytest.approx(0.7)  # no title penalty
    assert any("название подходит" in reason for reason in good.reasons)


def test_persona_exclude_blocks_only_that_persona() -> None:
    v = vacancy(
        title="Python-разработчик",
        description="Поддержка и миграция 1С, python, git, linux, sql",
        skills=json.dumps(["Python", "SQL", "Git", "Linux"]),
        salary_from=200000,
    )
    matches = {match.persona: match for match in evaluate(v, PERSONAS, FILTERS, now=NOW)}
    assert any("исключено «1С»" in item for item in matches["python_backend"].blockers)
    assert matches["js_fullstack"].blockers == []

    winner = best(list(matches.values()), PERSONAS)
    assert winner is not None and winner.persona == "js_fullstack"


def testtitle_hit_ignores_glue_words() -> None:
    qa_persona = {
        "id": "automation_qa",
        "target_titles": ["Инженер по тестированию", "QA automation"],
        "must_have": ["python"],
    }
    not_qa = vacancy(title="Старший инженер по разработке ПО (Python)")
    assert title_hit(not_qa, qa_persona) is None

    qa = vacancy(title="Инженер по тестированию (Python)")
    assert title_hit(qa, qa_persona) == "Инженер по тестированию"

    cpp = vacancy(title="C/C++ разработчик")
    assert title_hit(cpp, {"target_titles": ["C/C++ разработчик"]}) is not None


def test_title_scoped_exclude_spares_backend_postings() -> None:
    persona = {
        "id": "python_backend",
        "target_titles": ["Python разработчик"],
        "must_have": ["python"],
        "exclude": ["title:qa"],
    }
    qa = vacancy(title="Senior QA engineer", description="python")
    assert any("исключено «qa»" in item for item in blockers(qa, FILTERS, persona=persona))

    backend = vacancy(title="Python-разработчик", description="python, менторинг QA")
    assert blockers(backend, FILTERS, persona=persona) == []


def test_score_is_a_weighted_sum_and_best_skips_blocked() -> None:
    perfect = vacancy(
        skills=json.dumps(["Python", "SQL", "Linux", "Git", "FastAPI", "Docker"]),
        description="PostgreSQL",
        salary_from=200000,
        work_format="remote",
        experience="middle",
    )
    assert python_match(perfect).score == pytest.approx(1.0)

    weak = vacancy(
        title="Разработчик",
        skills=None,
        enriched_at=None,
        description="",
        salary_from=None,
        salary_to=None,
        work_format=None,
        experience="lead",
    )
    match = python_match(weak)
    # 0.45*0 + 0.25*0.25 + 0.15*0.4 + 0.15*0.5
    assert match.score == pytest.approx(0.198)

    blocked = python_match(vacancy(is_active=False))
    assert blocked.score > 0 and not blocked.passed
    assert best([blocked], PERSONAS) is None


def test_best_uses_persona_weight_on_ties() -> None:
    light = Match(persona="light", score=0.5, parts={})
    heavy = Match(persona="heavy", score=0.5, parts={})
    blocked = Match(persona="blocked", score=0.9, parts={}, blockers=["архив"])
    personas = [
        {"id": "light", "weight": 0.5},
        {"id": "heavy", "weight": 2.0},
        {"id": "blocked", "weight": 9.0},
    ]
    winner = best([light, heavy, blocked], personas)
    assert winner is not None and winner.persona == "heavy"


def test_agency_postings_score_lower() -> None:
    stack = "python sql linux git fastapi docker postgresql"
    direct = vacancy(company="Neowise", description=stack)
    agency = vacancy(company="Кадровое агентство Аспект", description=stack)
    direct_match = python_match(direct)
    agency_match = python_match(agency)
    assert agency_match.score == pytest.approx(round(direct_match.score * 0.9, 3))
    assert any("агентство" in gap for gap in agency_match.gaps)


def test_evaluate_can_target_one_persona() -> None:
    matches = evaluate(vacancy(), PERSONAS, FILTERS, now=NOW, persona="js_fullstack")
    assert [match.persona for match in matches] == ["js_fullstack"]


