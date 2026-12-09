# Progress

Updated: 2026-12-09

## Now

Step 4 (hard filters + persona scoring) is **done**; step 5 (cover letters with
a fact validator + Telegram review queue) is next. The roadmap lives in
`docs/DECISIONS.md` only.

## Done on 2026-12-09

Step 3.5 — enrichment from the hh page:
- `sources/hh_page.py`: JSON-LD `JobPosting` + `data-qa` parser (skills, grade,
  full text, `validThrough`, employment type, gross/net, archive markers).
- `enrich.py` + `jobpilot enrich`: per cluster, resumable via `enriched_at`,
  stops on 403/429, writes the page snapshot to the cluster primary.
- Schema version 2 with `db/migrations.py`; live DB migrated, 545 rows intact.
- `feed` hides archived postings (`--show-archived` opts in); `stats` counts
  enriched pages and archived postings.

Step 4 — scoring:
- `normalize/score.py`: `blockers()` + `evaluate()`/`best()` with weights
  `0.45/0.25/0.15/0.15`, `reasons[]`/`gaps[]`/`parts`; skills word-bounded with
  aliases and a `target_titles` check (40% penalty on a miss); salary net of
  NDFL; agency postings ×0.9; `title:`-scoped persona exclusions.
- `shortlist.py` service; CLI `feed --score/--min-score/--persona`,
  `shortlist --explain/--json`, `show <id>`, `open <id>`.
- Config: weights, salary target, freshness in `filters.yml`.
- Tests: `test_score.py` (components, blockers, penalties, ties),
  `test_rank_cli.py` (shortlist/feed/show/open over a seeded DB).

## Next

1. Fill `config/profile.yml` `facts` + `projects` (blocker for step 5).
2. Letter generator + fact validator (numbers/technologies/companies must exist
   in the profile).
3. Telegram review queue; nothing is sent without a human approval.
4. Re-enrich after each collect (`enrich --top 40`); coverage is 116 of 392
   clusters.

## Blockers / notes

- `config/profile.yml` `facts` / `projects` are empty; TG channel, LLM key and
  IMAP app-password are not configured yet.
- Persona weights/titles are first guesses — calibrate on real applications.
- hh returns HTTP 403 after ~100 pages at 1 req/s; keep 0.5 rps + stop-on-403.
- No static type checker, no coverage gate, no pre-commit hooks (optional).
