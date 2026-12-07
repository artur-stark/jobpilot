# Progress

Updated: 2026-12-08

## Now
- Step 3.5 (enrichment from the hh vacancy page) is next; step 4 (hard filters +
  scoring) follows it. The roadmap lives in `docs/DECISIONS.md` only.

## Next
1. `sources/hh_page.py` + `jobpilot enrich`: skills, full description,
   experience, `validThrough`, `is_active`; a migration for the new columns.
2. Hard filters from `config/filters.yml`, then scoring with `reasons[]`/`gaps[]`.
3. CLI surfacing (`feed --score`, `shortlist`, `show <id>`) with tests.

## Blockers / notes
- `config/profile.yml` `facts` and `projects` are empty — required before step 5.
- CLI orchestration is untested; an in-memory integration test is pending.
- No static type checker, no coverage gate, no pre-commit hooks (optional).

## Verified (2026-12-08)
- `ruff check src tests` → clean.
- `pytest` → 43 passed.
- Python 3.12.3 in `.venv`; HEAD `be6b237`, tree clean apart from the process
  files added by the review.
