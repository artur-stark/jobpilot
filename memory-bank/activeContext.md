# Active Context

Updated: 2026-12-09 · branch `main` · steps 3.5 and 4 shipped, step 5 is next.

## Current focus

**Step 5 — cover letters + review queue.** Steps 3.5 (enrichment) and 4
(scoring) are done, so the pipeline can now say *which* vacancy is worth a letter
and *why*. What is missing for step 5 is the fuel: `config/profile.yml` still has
empty `facts` and `projects`.

What step 4 delivered:
- `src/jobpilot/normalize/score.py` — `blockers()` (hard filters) and
  `evaluate()`/`best()`: weights `0.45 skills + 0.25 seniority + 0.15 salary +
  0.15 format` from `config/filters.yml`, with `reasons[]`, `gaps[]`, per-component
  `parts` and `passed`. Skills are word-bounded with aliases; a `target_titles`
  miss costs 40%; salary is compared net of NDFL (13%); agencies keep 90%.
- `src/jobpilot/shortlist.py` — service: primaries → ranked, hard filters →
  `--min-score` → sort by score/freshness.
- CLI: `feed --score/--min-score/--persona`, `shortlist [--top|--min-score|
  --persona|--explain|--json|--show-archived]`, `show <id>` (card + persona
  table + reasons/gaps), `open <id> [--print]`.
- Config: weights, `salary.target_min`, `freshness.max_age_days` in
  `filters.yml`; `title:qa` / `title:тестировщик` scoped exclusions in
  `profile.yml`.

## Verified numbers (2026-12-09)

- `pytest` → all green (86+ tests); `ruff check src tests` → clean.
- Live shortlist on the 545-row DB: top-10 is fullstack/backend/QA-automation/
  embedded with scores 0.70–0.83; archived, scam, junior-without-salary, stale
  and out-of-geo rows are gone. `show` renders the persona table and reasons.
- First dry run exposed two ranking bugs, both fixed and pinned by tests: a QA
  posting scored highest for the backend persona (shared keywords, no title
  check), and "Инженер по разработке" matched "Инженер по тестированию" through
  the word "по".

## Next steps (step 5)

1. Fill `config/profile.yml`: `facts` (with numbers) and `projects` — required
   before any letter is generated.
2. `letters/generate.py`: persona + vacancy → letter from profile facts only,
   `letters/validate.py` rejecting every number/technology/company that is not in
   the profile. A fact without a source never reaches an outgoing message.
3. Telegram review queue (aiogram) — human approves, nothing auto-sends.
4. Tests: validator rejects invented facts, letter picks the most relevant
   project by stack overlap.

## Blockers / open questions

- `config/profile.yml` `facts` / `projects` empty; also missing: TG channel id,
  LLM key (optional), IMAP app-password (later, tracker).
- `personas` weights and `target_titles` are first guesses; calibrate against
  the first ~20 real applications.
- Enrichment coverage 116 of 392 clusters: run `enrich --top 40` after each
  collect.
- Superjob API 403 / SPA, getmatch Next.js, Habr no JSON-LD — all parked.

## Links

- Roadmap & decisions: `docs/DECISIONS.md`
- Overview & live numbers: `README.md`
- Conventions: `.clinerules`
