# Decisions & canonical roadmap

Single source of truth for **stage numbering** and key engineering decisions.
`README.md` summarizes; if they disagree, trust this file and fix the README.
The roadmap lives here only — `memory-bank/progress.md` tracks now/next.

> Added 2026-12-08 by an external review, amended the same day. No source code
> was changed by the review itself.

## Canonical roadmap (steps)

1. Generic `feed` / `jsonapi` adapters + declarative YAML mapping — **done**
2. Dedupe: exact fingerprint + fuzzy merge (clusters, primary record) — **done**
3. hh.ru via search RSS (16 queries; area 3 = Ekb, 113 = RF remote) — **done**
3.5. Enrichment from the hh vacancy page (skills, full text, `validThrough`,
   archive state) — **done** (2026-12-09)
4. Hard filters + scoring against 4 personas — **done** (2026-12-09)
5. Cover letters with a fact validator + Telegram review queue — **next**
6. Tracker with reminders + funnel analytics — **planned**

Why 3.5 went before 4: scoring weighs skills at 0.45, but only the page carries
them. The RSS summary is ~140 characters, has no skills and no grade (238 of 545
rows had `experience = NULL`), and no liveness signal — an Ekaterinburg posting
from 20.11 was archived on 23.11 and still showed as fresh. Verified on a live
page: an anonymous `httpx` GET returns 816 KB of SSR markup with `JobPosting`
JSON-LD (3200-char description, `datePosted`, `validThrough`, `jobLocation`), a
9-item skills list via `[data-qa="skills-element"]` and the
`vacancy-archive-description` marker. No new dependency: `httpx` and
`selectolax` are already in use.

What step 3.5 shipped (2026-12-09): `sources/hh_page.py` (parser),
`enrich.py` (selection + writes), `jobpilot enrich [--top|--all|--ids|--rps|
--dry-run]`, schema version 2 with a migration, `feed` hides archived postings
(`--show-archived` opts back in), `stats` shows `pages enriched` /
`postings archived`. First pass: 116 pages, 49 with skills, 51 archived, 12
requests rejected with 403 (see the rate-limit note below).

What step 4 shipped (2026-12-09): `normalize/score.py` (hard filters + the
weighted score with `reasons[]`/`gaps[]`), `shortlist.py` (service: primaries →
ranked), CLI `feed --score/--min-score/--persona`, `shortlist [--top|--min-score|
--persona|--explain|--json]`, `show <id>`, `open <id>`. Weights, salary target,
freshness and the agency policy became part of `config/filters.yml`.

The stale header of `config/filters.yml` ("step 3 of the roadmap") was fixed in
place: filters + scoring is **Step 4**.

## Key decisions (with rationale)

- **hh.ru: RSS for discovery, page for structure.** `api.hh.ru` answers 403
  anonymously and an app goes through moderation; every search is also exposed
  as RSS with no token, so collection uses that: 20 items/query × 16 narrow
  queries, then dedupe (live: 259 postings, 100% company/city, 49% salary,
  0 errors). Structural fields — skills, full description, `validThrough`,
  archive state — come from the SSR vacancy page in step 3.5. The API stays a
  future upgrade, not a blocker.
- **hh page parsing anchors on JSON-LD and `data-qa`, never on CSS classes.**
  `JobPosting` JSON-LD gives title/company/city/description/`datePosted`/
  `validThrough`; `data-qa` markers give skills, grade and the archive state
  (hh keeps those stable for its own tests, class names are hashed per build).
  The grade falls back to the `Требуемый опыт:` meta tag because archived pages
  hide the info block.
- **Archived ≠ the words "в архиве".** That phrase also appears in the state of
  live postings, so liveness is decided by the `vacancy-archive-description` /
  `vacancy-title-archived-text` markers. Checked both ways on live pages: two
  archived ids carried the markers and the banner, two live ones carried neither.
- **Enrichment is per cluster and resumable.** One request per cluster (a job
  appears in 2–6 hh queries), the parsed fields are written to the primary row
  the feed displays, and `enriched_at` marks the cluster as done so a rerun skips
  it. Selection is a cheap offline score (persona titles/tags, salary, remote,
  home city) — it orders candidates, it is not the step 4 scoring.
- **hh rate-limits sustained crawling.** 1 req/s for ~100 pages returned HTTP
  403 on 12 of 150 requests. Defaults are now `enrich_rps = 0.5` with jitter,
  `enrich_top = 40`, `enrich_max = 100`, and a run **stops at the first 403/429**
  instead of retrying; the un-enriched clusters simply come back next run. This
  is a hard limit to design around, not to bypass.
- **Scoring is explainable and config-driven.** Weights (0.45 skills / 0.25
  seniority / 0.15 salary / 0.15 format), the salary target, freshness and the
  agency policy live in `config/filters.yml`; personas and their `target_titles`
  live in `config/profile.yml`. Every score ships with `reasons[]` and `gaps[]`,
  so `shortlist --explain` and `show` answer "why" without a debugger.
- **The title is part of relevance, not decoration.** Shared keywords are not
  relevance — a QA posting also lists python and git, and an early dry run put
  "Senior QA / Lead QA" on top for the backend persona. The skills component now
  requires a `target_titles` match and cuts 40% otherwise; glue words ("по", "и")
  are ignored so "Инженер по разработке" does not match "Инженер по
  тестированию". A persona can scope a word to the title with `title:qa`.
- **Salary is compared net of tax.** hh marks gross postings ("до вычета
  налогов"), so the score converts them with NDFL 13% before comparing against
  `salary.target_min`; a missing range scores 0.4 instead of 0, a foreign
  currency 0.5 — the pipeline does not pretend to know an exchange rate.
- **Hard filters are separate from the score.** Archived postings, expired
  `validThrough`, stale feeds, scam markers, wrong geography, wrong grade and
  persona exclusions remove a vacancy (`blockers[]`) instead of merely lowering
  its score; `feed --score` and `shortlist` drop those rows.
- **Source-agnostic downstream.** Everything after `RawVacancy` ignores the board;
  a new board is usually a `config/sources.yml` entry, not a new module.
- **Dedupe is two-stage.** Exact `sha256(company | title | description[:1500])`
  after normalisation; then fuzzy `rapidfuzz.token_set_ratio ≥ 92` on
  `company + title` within a 14-day window; different seniority never merges; the
  cluster keeps a primary record by source priority plus provenance links.
- **Heuristic extraction, pinned by tests.** salary / company / level / format /
  city / language / refs are recovered heuristically; `parse_labeled_block`
  splits hh labels by the next known label (line breaks are collapsed upstream).
- **Migrations before columns.** `init_db()` is `SQLModel.metadata.create_all()`,
  which never alters an existing table. Every schema change therefore ships with
  a migration in `db/migrations.py` that checks `PRAGMA table_info` and applies
  `ALTER TABLE ADD COLUMN`, bumping `PRAGMA user_version` (that is the
  `schema_version`, currently 2) — or with Alembic once the churn justifies it.
  Without this the collector works on a fresh clone and breaks on the local
  database. Covered by `tests/test_migrations.py` against a v1 database.
- **No mass-apply bot.** Volume is not the bottleneck; the pipeline filters,
  explains and prepares, with a human approving each send. Anti-bot limits are a
  design constraint, not something to work around.
- **No secrets in the database.** Tokens live only in `.env` (git-ignored).
- **Fact-safe cover letters.** The letter generator validates every number,
  technology and company name against `config/profile.yml`; a fact not written
  there never appears in an outgoing message.

## Tooling policy (MCP servers)

- **Playwright** — interactive and authenticated flows only: `inbox` (response
  statuses from the hh account), `apply` (opens the form and fills the letter,
  the human presses send), and sites without SSR. Never LinkedIn, never captcha
  solving, never bulk applications. Session state lives in a local
  `storage_state.json` covered by `.gitignore`.
- **Tavily** — discovery and vetting: hunting new sources, company checks,
  salary benchmarks, letter personalisation. Results are a pointer to sources:
  a fact without a loadable URL is not used.
- **Context7** — verify library APIs (SQLModel, httpx, selectolax, feedparser,
  rapidfuzz, rich, pydantic-settings, later aiogram) before coding against them;
  the versions pinned in `pyproject.toml` win.

## Open / optional improvements

- Add a static type checker (mypy or pyright) to CI.
- Add a coverage gate and pre-commit hooks (ruff, quick pytest).
- Integration test for `collect → dedupe → feed` on an in-memory database: the
  feed and ranking side is covered (`tests/test_feed_cli.py`,
  `tests/test_rank_cli.py`), the network fetch is not.
- Enrichment coverage is still partial (116 of 392 clusters); a daily
  `enrich --top 40` plus a slower `--all` seed closes the gap.
- Persona weights and `target_titles` are still guesses; calibrate them against
  the first 20 real applications before trusting the ordering.
- Source health check (which feeds are still alive) and salary benchmarks.
- Consider splitting `normalize/extract.py` (largest module) as it grows.
