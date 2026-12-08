from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobpilot.cli import main
from jobpilot.db import init_db, make_engine
from jobpilot.db.session import session_scope
from jobpilot.normalize.dedupe import insert_vacancy
from jobpilot.sources.base import RawVacancy


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'feed.db'}"
    engine = make_engine(url)
    init_db(engine)
    with session_scope(engine) as session:
        live = insert_vacancy(
            session,
            RawVacancy(
                source="hh_ekb_python",
                external_id="111",
                url="https://hh.ru/vacancy/111",
                title="Python-разработчик",
                company="Live Co",
                city="Екатеринбург",
            ),
            priority=15,
        )
        dead = insert_vacancy(
            session,
            RawVacancy(
                source="hh_ekb_python",
                external_id="222",
                url="https://hh.ru/vacancy/222",
                title="PHP-разработчик",
                company="Archived Co",
                city="Екатеринбург",
            ),
            priority=15,
        )
        live.vacancy.is_active = True
        dead.vacancy.is_active = False
        session.add(live.vacancy)
        session.add(dead.vacancy)
    return url


def _run_feed(capsys: pytest.CaptureFixture[str], db_url: str, *extra: str) -> list[dict]:
    assert main(["feed", "--json", "--db", db_url, *extra]) == 0
    return json.loads(capsys.readouterr().out)


def test_feed_hides_archived_postings(
    capsys: pytest.CaptureFixture[str], db_url: str
) -> None:
    items = _run_feed(capsys, db_url)
    assert [item["title"] for item in items] == ["Python-разработчик"]


def test_feed_show_archived_returns_everything(
    capsys: pytest.CaptureFixture[str], db_url: str
) -> None:
    items = _run_feed(capsys, db_url, "--show-archived")
    assert sorted(item["title"] for item in items) == [
        "PHP-разработчик",
        "Python-разработчик",
    ]
    assert {item["is_active"] for item in items} == {True, False}

