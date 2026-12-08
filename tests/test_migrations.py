from __future__ import annotations

import sqlite3
from pathlib import Path

from jobpilot.db.migrations import SCHEMA_VERSION, ensure_schema, schema_version
from jobpilot.db.session import init_db, make_engine

NEW_COLUMNS = {"skills", "is_active", "valid_through", "employment_type", "salary_gross",
               "enriched_at", "enriched"}


def _legacy_db(path: Path) -> None:
    """A v1 database: the table exists, the enrichment columns do not."""
    with sqlite3.connect(path) as conn:
        conn.execute(
            "create table vacancy (id integer primary key, source text, external_id text,"
            " url text, title text, description text)"
        )
        conn.execute(
            "insert into vacancy (source, external_id, url, title, description)"
            " values ('hh_ekb_python', '1', 'https://hh.ru/vacancy/1', 'Old row', 'body')"
        )


def _columns(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {row[1] for row in conn.execute("pragma table_info(vacancy)")}


def test_migration_adds_columns_and_keeps_rows(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    _legacy_db(db)
    assert not (NEW_COLUMNS & _columns(db))

    engine = make_engine(f"sqlite:///{db}")
    ensure_schema(engine)

    assert NEW_COLUMNS <= _columns(db)
    assert schema_version(engine) == SCHEMA_VERSION
    with sqlite3.connect(db) as conn:
        assert conn.execute("select title from vacancy").fetchone() == ("Old row",)


def test_migration_is_idempotent(tmp_path: Path) -> None:
    db = tmp_path / "legacy.db"
    _legacy_db(db)
    engine = make_engine(f"sqlite:///{db}")
    ensure_schema(engine)
    first = _columns(db)
    ensure_schema(engine)
    assert _columns(db) == first


def test_init_db_on_fresh_database_sets_schema_version(tmp_path: Path) -> None:
    db = tmp_path / "fresh.db"
    engine = make_engine(f"sqlite:///{db}")
    init_db(engine)
    assert schema_version(engine) == SCHEMA_VERSION
    assert NEW_COLUMNS <= _columns(db)
