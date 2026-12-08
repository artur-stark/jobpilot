# Active Context

Updated: 2026-12-09 · branch `main` · step 3.5 shipped (uncommitted at the time of
writing), step 4 is next.

## Current focus

**Step 4 — hard filters + persona scoring.** Enrichment (3.5) is done, so skills
and liveness now exist in the database.

What 3.5 delivered:
- `src/jobpilot/sources/hh_page.py` — SSR page parser. Anchors: `JobPosting`
  JSON-LD (title/company/city/description/`datePosted`/`validThrough`) and
  `data-qa` markers (`skills-element`, `vacancy-experience`,
  `common-employment-text`, `vacancy-archive-description`). Grade falls back to
  the `Требуемый опыт:` meta tag for archived pages.
- `src/jobpilot/enrich.py` — candidate selection (coarse persona/salary/remote/
  city score + the seniority/scam/geo subset of `filters.yml`), one request per
  cluster, writes to the cluster primary, `enriched_at` = done marker,
  `--dry-run`, stop-on-403.
- `db/migrations.py` — `PRAGMA user_version` = schema version (now 2) plus
  `ALTER TABLE ADD COLUMN` for `skills`, `is_active`, `valid_through`,
  `employment_type`, `salary_gross`, `enriched_at`, `enriched`.
- CLI: `jobpilot enrich [--top N|--all|--ids ID|--rps R|--dry-run]`,
  `feed --show-archived` (archived hidden by default), `stats` counts enriched
  pages and archived postings.

## Verified numbers (2026-12-09)

- `pytest` → 63 passed; `ruff check src tests` → clean.
- Migration applied to the live DB: `user_version = 2`, 545 rows intact.
- First enrichment pass: 116 pages, 49 with skills, 51 archived, 12 × HTTP 403.
  Rate limiting starts after ~100 pages at 1 req/s → defaults are now 0.5 rps,
  40 per run, stop at the first 403/429.
- Archive detection checked on live pages in both directions (2 archived with
  markers + banner, 2 live with neither).

## Next steps (step 4)

1. `normalize/score.py`: hard filters from `config/filters.yml` (geo, seniority,
   scam patterns, salary floor) and the weighted score
   `0.45 skills + 0.25 seniority + 0.15 salary + 0.15 format` with `reasons[]`
   and `gaps[]`; skills come from `Vacancy.skill_list`.
2. CLI: `feed --score`, `shortlist`, `show <id>`, `open <id>`.
3. Tests: scoring table-driven per persona, plus a `collect → dedupe → feed`
   integration test on in-memory SQLite.

## Blockers / open questions

- `config/profile.yml` `facts` and `projects` are empty — required for step 5
  (cover letters). Also still missing: TG channel, IMAP app-password, LLM key.
- Enrichment coverage is 116 of 392 clusters; run `enrich --top 40` after each
  collect, with the occasional slower `--all`.
- Superjob API answers 403 and its site is an SPA; getmatch is a Next.js client
  app; Habr vacancy pages carry no JSON-LD (RSS only). All parked.

## Links

- Roadmap & decisions: `docs/DECISIONS.md`
- Overview & live numbers: `README.md`
- Conventions: `.clinerules`
