"""Tiny, idempotent schema migrations for SQLite.

`SQLModel.metadata.create_all()` creates missing tables but never alters an
existing one, so a new column would silently never appear in a live database
(`data/jobpilot.db` is git-ignored, so a fresh clone would work while the local
one breaks). Each migration here checks the current schema first and bumps
`PRAGMA user_version`, which doubles as the `schema_version`.
"""

from __future__ import annotations

from sqlalchemy.engine import Engine

# 1 = initial schema (tables only), 2 = enrichment fields from the hh page
SCHEMA_VERSION = 2

# (table, column, ddl) - additive changes only
_COLUMNS_V2: tuple[tuple[str, str, str], ...] = (
    ("vacancy", "skills", "TEXT"),
    ("vacancy", "is_active", "BOOLEAN"),
    ("vacancy", "valid_through", "DATETIME"),
    ("vacancy", "employment_type", "VARCHAR"),
    ("vacancy", "salary_gross", "BOOLEAN"),
    ("vacancy", "enriched_at", "DATETIME"),
    ("vacancy", "enriched", "TEXT"),
)


def schema_version(engine: Engine) -> int:
    if engine.dialect.name != "sqlite":
        return SCHEMA_VERSION
    with engine.connect() as conn:
        return int(conn.exec_driver_sql("PRAGMA user_version").scalar() or 0)


def ensure_schema(engine: Engine) -> int:
    """Bring an existing database up to `SCHEMA_VERSION`; returns the version."""
    if engine.dialect.name != "sqlite":
        return SCHEMA_VERSION
    with engine.begin() as conn:
        version = int(conn.exec_driver_sql("PRAGMA user_version").scalar() or 0)
        if version >= SCHEMA_VERSION:
            return version
        existing = {
            row[1] for row in conn.exec_driver_sql("PRAGMA table_info(vacancy)").fetchall()
        }
        if not existing:
            # table does not exist yet: create_all() builds it with every column
            conn.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
            return SCHEMA_VERSION
        for table, column, ddl in _COLUMNS_V2:
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        conn.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return SCHEMA_VERSION
