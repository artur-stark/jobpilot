from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jobpilot.cli import main
from jobpilot.db import init_db, make_engine
from jobpilot.db.session import session_scope
from jobpilot.normalize.dedupe import insert_vacancy
from jobpilot.sources.base import RawVacancy

NOW = datetime.now(UTC)


def _add(session, **fields) -> int:
    raw = RawVacancy(
        source=fields.pop("source", "hh_ekb_python"),
        external_id=fields.pop("external_id"),
        url=fields.pop("url"),
        title=fields.pop("title"),
        company=fields.get("company"),
        description=fields.get("description", ""),
        city=fields.get("city"),
        work_format=fields.get("work_format"),
        experience=fields.get("experience"),
        salary_from=fields.get("salary_from"),
        salary_to=fields.get("salary_to"),
        currency=fields.get("currency", "RUB"),
        published_at=fields.pop("published_at", NOW - timedelta(days=1)),
    )
    vacancy = insert_vacancy(session, raw, priority=15).vacancy
    vacancy.skills = fields.get("skills")
    vacancy.enriched_at = fields.get("enriched_at", NOW)
    vacancy.is_active = fields.get("is_active")
    vacancy.valid_through = fields.get("valid_through")
    vacancy.salary_gross = fields.get("salary_gross")
    session.add(vacancy)
    session.flush()
    return vacancy.id


def _run(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str]:
    code = main(argv)
    return code, capsys.readouterr().out


@pytest.fixture()
def db(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'rank.db'}"
    engine = make_engine(url)
    init_db(engine)
    ids: dict[str, int] = {}
    with session_scope(engine) as session:
        ids["good"] = _add(
            session,
            external_id="1",
            url="https://hh.ru/vacancy/1",
            title="Python-разработчик (FastAPI)",
            company="Neowise",
            description="python sql linux git docker",
            skills=json.dumps(["Python", "SQL", "Linux", "Git", "FastAPI", "Docker"]),
            city="Екатеринбург",
            work_format="remote",
            experience="middle",
            salary_from=200000,
            is_active=True,
        )
        ids["weak"] = _add(
            session,
            external_id="2",
            url="https://hh.ru/vacancy/2",
            title="Разработчик",
            company="NoName",
            description="общие обязанности",
            city="Екатеринбург",
            work_format="office",
            experience="middle",
            is_active=True,
        )
        ids["archived"] = _add(
            session,
            external_id="3",
            url="https://hh.ru/vacancy/3",
            title="Python-разработчик",
            company="Ghost",
            description="python sql linux git",
            skills=json.dumps(["Python", "SQL", "Linux", "Git"]),
            city="Екатеринбург",
            work_format="remote",
            experience="middle",
            salary_from=200000,
            is_active=False,
        )
        ids["junior"] = _add(
            session,
            external_id="4",
            url="https://hh.ru/vacancy/4",
            title="Junior Python-разработчик",
            company="Startup",
            description="python sql linux git",
            city="Екатеринбург",
            work_format="remote",
            experience="junior",
            is_active=True,
        )
        ids["scam"] = _add(
            session,
            external_id="5",
            url="https://hh.ru/vacancy/5",
            title="Python-разработчик",
            company="Suspicious",
            description="python sql. Просим вложить средства в обучение",
            city="Екатеринбург",
            work_format="remote",
            experience="middle",
            salary_from=300000,
            is_active=True,
        )
        ids["stale"] = _add(
            session,
            external_id="6",
            url="https://hh.ru/vacancy/6",
            title="Python-разработчик",
            company="Old News",
            description="python sql linux git",
            city="Екатеринбург",
            work_format="remote",
            experience="middle",
            salary_from=200000,
            published_at=NOW - timedelta(days=90),
            is_active=True,
        )
    return engine, url, ids


def test_shortlist_keeps_only_viable_vacancies(db, capsys) -> None:
    _, url, ids = db
    code, out = _run(capsys, ["shortlist", "--json", "--db", url, "--top", "10"])
    assert code == 0
    items = json.loads(out)
    titles = [item["title"] for item in items]
    assert "Python-разработчик (FastAPI)" in titles
    assert "Разработчик" in titles  # weak but not blocked
    for skipped in ("Ghost", "Startup", "Suspicious", "Old News"):
        assert all(item["company"] != skipped for item in items)
    assert items[0]["title"] == "Python-разработчик (FastAPI)"
    assert items[0]["score"] >= items[-1]["score"]
    assert items[0]["id"] == ids["good"]
    assert items[0]["reasons"] and isinstance(items[0]["parts"], dict)


def test_shortlist_min_score_and_persona_filters(db, capsys) -> None:
    _, url, _ = db
    code, out = _run(capsys, ["shortlist", "--json", "--db", url, "--min-score", "0.8"])
    assert code == 0
    items = json.loads(out)
    assert [item["title"] for item in items] == ["Python-разработчик (FastAPI)"]

    code, out = _run(
        capsys,
        ["shortlist", "--json", "--db", url, "--persona", "js_fullstack", "--top", "50"],
    )
    assert code == 0
    assert {item["persona"] for item in json.loads(out)} == {"js_fullstack"}


def test_shortlist_rejects_unknown_persona(db, capsys) -> None:
    _, url, _ = db
    code, out = _run(capsys, ["shortlist", "--db", url, "--persona", "nope"])
    assert code == 1
    assert "unknown persona" in out


def test_feed_score_sorts_and_hides_blocked(db, capsys) -> None:
    _, url, _ = db
    code, out = _run(capsys, ["feed", "--json", "--db", url, "--score", "--limit", "10"])
    assert code == 0
    items = json.loads(out)
    assert items[0]["title"] == "Python-разработчик (FastAPI)"
    assert items[0]["score"] > 0
    assert {"score", "persona", "reasons", "gaps"} <= set(items[0])
    scores = [item["score"] for item in items]
    assert scores == sorted(scores, reverse=True)
    for skipped in ("Ghost", "Startup", "Suspicious", "Old News"):
        assert all(item["company"] != skipped for item in items)


def test_feed_without_score_keeps_archived_filter(db, capsys) -> None:
    _, url, _ = db
    code, out = _run(capsys, ["feed", "--json", "--db", url, "--limit", "10"])
    assert code == 0
    items = json.loads(out)
    assert all(item["company"] != "Ghost" for item in items)
    assert all("score" not in item for item in items)


def test_show_prints_card_and_scores(db, capsys) -> None:
    _, url, ids = db
    code, out = _run(capsys, ["show", str(ids["good"]), "--db", url])
    assert code == 0
    assert "Python-разработчик (FastAPI)" in out
    assert "best:" in out
    assert "навыки:" in out
    assert "https://hh.ru/vacancy/1" in out

    code, out = _run(capsys, ["show", str(ids["archived"]), "--json", "--db", url])
    assert code == 0
    payload = json.loads(out)
    statuses = {match["persona"]: match["passed"] for match in payload["matches"]}
    assert statuses and not any(statuses.values())


def test_show_unknown_id(db, capsys) -> None:
    _, url, _ = db
    code, out = _run(capsys, ["show", "9999", "--db", url])
    assert code == 1
    assert "no vacancy with id 9999" in out


def test_open_prints_url_without_launching_a_browser(db, capsys) -> None:
    _, url, ids = db
    code, out = _run(capsys, ["open", str(ids["good"]), "--print", "--db", url])
    assert code == 0
    assert "https://hh.ru/vacancy/1" in out


