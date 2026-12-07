# Active Context

Updated: 2026-12-08 · branch `main` · HEAD `be6b237` · tree clean apart from the
untracked process files listed below

## What changed on 2026-12-08 (read this first)

Process docs were added by an **external review** and amended the same day —
**no source code changed**:

- `.clinerules` — project conventions (auto-loaded by Cline).
- `memory-bank/activeContext.md` + `memory-bank/progress.md` — this living state.
- `docs/DECISIONS.md` — canonical roadmap (the only place the step list lives),
  key decisions, the migrations rule and the tooling policy.

Amendments after the review: the blanket "no HTML scraping" rule became
"RSS/API for discovery, SSR page allowed for structure"; the migration
requirement for schema changes was recorded; the MCP tooling policy was added;
the `config/filters.yml` header drift ("step 3") was fixed in place instead of
being documented as a known issue.

## Current focus

Step 3.5 (next): **enrichment from the hh vacancy page**, because step 4 scores
skills that only the page carries.
- Verified: an anonymous `httpx` GET returns 816 KB of SSR markup with
  `JobPosting` JSON-LD (3200-char description, `datePosted`, `validThrough`,
  `jobLocation`), 9 skills via `[data-qa="skills-element"]`,
  `vacancy-experience` → "3–6 лет", archive markers
  `vacancy-archive-description` / `vacancy-title-archived-text`.
- Needed: `sources/hh_page.py`, `jobpilot enrich --top N` (polite and
  resumable), new columns + migration, `is_active` filtering before scoring.

## Next steps (3)
1. Page adapter + `enrich` + migration (`skills`, `is_active`, `valid_through`,
   `enriched_at`).
2. Scoring: persona `target_titles` / `must_have` / `nice_have` → score with
   human-readable reasons; archived and stale postings excluded.
3. CLI surfacing (`feed --score`, `shortlist`, `show <id>`) and tests.

## Blockers / open questions
- `config/profile.yml` `facts` and `projects` are empty — required for Step 5.
- hh rate limits: keep ≤1 req/s and a per-run cap; decide whether the
  authenticated `inbox` flow is wanted for Step 6.

## Links
- Roadmap & decisions: `docs/DECISIONS.md`
- Overview & live numbers: `README.md`
- Conventions: `.clinerules`
