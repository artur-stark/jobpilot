# Progress

Updated: 2026-12-09

## Now

Step 3.5 (hh page enrichment) is **done**; step 4 (hard filters + persona
scoring) is next. The roadmap lives in `docs/DECISIONS.md` only.

## Done on 2026-12-09

- `sources/hh_page.py`: JSON-LD `JobPosting` + `data-qa` parser (skills, grade,
  full text, `validThrough`, employment type, gross/net, archive markers).
- `enrich.py` + `jobpilot enrich [--top|--all|--ids|--rps|--dry-run]`: per
  cluster, resumable via `enriched_at`, stops on 403/429, writes the page
  snapshot to the cluster primary.
- Schema version 2 with `db/migrations.py` (`PRAGMA user_version` +
  `ALTER TABLE ADD COLUMN`); live DB migrated with 545 rows intact.
- `feed` hides archived postings (`--show-archived` opts in); `stats` counts
  `pages enriched` / `postings archived`.
- Tests: `test_hh_page.py`, `test_migrations.py`, `test_enrich.py`,
  `test_feed_cli.py`; `pytest` green, `ruff` clean.

## Next

1. `normalize/score.py`: hard filters from `config/filters.yml`, weighted score
   `0.45 skills + 0.25 seniority + 0.15 salary + 0.15 format`, `reasons[]` /
   `gaps[]`.
2. CLI surfacing (`feed --score`, `shortlist`, `show <id>`, `open <id>`).
3. Integration test `collect → dedupe → feed` on in-memory SQLite.
4. Re-enrich after each collect (`enrich --top 40`); coverage today is 116 of
   392 clusters.

## Blockers / notes

- `config/profile.yml` `facts` and `projects` are empty — required before step 5.
  Still missing: TG channel, IMAP app-password, LLM key.
- hh returns HTTP 403 after ~100 pages at 1 req/s; keep 0.5 rps + stop-on-403.
- No static type checker, no coverage gate, no pre-commit hooks (optional).
