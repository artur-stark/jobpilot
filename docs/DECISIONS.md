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
   archive state) — **next**
4. Hard filters + scoring against 4 personas — **planned**
5. Cover letters with a fact validator + Telegram review queue — **planned**
6. Tracker with reminders + funnel analytics — **planned**

Why 3.5 goes before 4: scoring weighs skills at 0.45, but only the page carries
them. The RSS summary is ~140 characters, has no skills and no grade (238 of 545
rows have `experience = NULL`), and no liveness signal — an Ekaterinburg posting
from 20.11 was archived on 23.11 and still shows as fresh. Verified on a live
page: an anonymous `httpx` GET returns 816 KB of SSR markup with `JobPosting`
JSON-LD (3200-char description, `datePosted`, `validThrough`, `jobLocation`), a
9-item skills list via `[data-qa="skills-element"]` and the
`vacancy-archive-description` marker. No new dependency: `httpx` and
`selectolax` are already in use.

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
  a `schema_version` step that applies `ALTER TABLE ADD COLUMN` to the current
  `data/jobpilot.db` (545 rows, git-ignored) — or with Alembic once the churn
  justifies it. Without this the collector works on a fresh clone and breaks on
  the local database.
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
  CLI orchestration has no test today.
- Source health check (which feeds are still alive) and salary benchmarks.
- Consider splitting `normalize/extract.py` (largest module) as it grows.
