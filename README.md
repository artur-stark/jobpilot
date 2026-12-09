# jobpilot

A personal vacancy pipeline: collect postings from many job boards, collapse
duplicates into clusters, and (next) score them against a candidate profile and
route the best ones to a review queue.

> **По-русски, коротко.** Собирает вакансии из нескольких источников (RSS/JSON API),
> склеивает дубли в кластеры, разбирает зарплату/город/грейд/формат и показывает
> единый фид в CLI. Дальше по плану: скоринг по 4 «персонам», генерация писем
> с валидацией фактов, трекер откликов. Сделано под рынок РФ (Екатеринбург + удалёнка).

[![CI](https://github.com/artur-stark/jobpilot/actions/workflows/ci.yml/badge.svg)](https://github.com/artur-stark/jobpilot/actions/workflows/ci.yml)

---

## Status

| Step | Scope | State |
| --- | --- | --- |
| 1 | Generic `feed` (RSS/Atom) and `jsonapi` adapters, declarative YAML mapping | done |
| 2 | Dedupe: exact fingerprint + fuzzy merge, cluster with a primary record | done |
| 3 | hh.ru: 16 search RSS feeds (Ekb `area 3`, remote RF `area 113`), no app needed | done |
| 3.5 | Enrichment from the hh vacancy page: skills, full text, `validThrough`, archive state | next |
| 4 | Hard filters + scoring against 4 personas (python / js / embedded / qa) | planned |
| 5 | Cover letters with a fact validator, Telegram review queue | planned |
| 6 | Tracker with follow-up reminders and funnel analytics | planned |

Canonical roadmap and decisions: [`docs/DECISIONS.md`](docs/DECISIONS.md);
current state: [`memory-bank/`](memory-bank/); agent conventions: `.clinerules`.

### hh.ru without an application

`api.hh.ru/vacancies` answers **403** to anonymous requests — even for a single
vacancy — and an app on `dev.hh.ru` goes through moderation. But hh also exposes
every search as an **RSS feed**, and that one needs no token, app or approval:

```bash
curl 'https://hh.ru/search/vacancy/rss?text=python&area=3&professional_role=96&order_by=publication_time'
# 20 newest postings, summary with labelled fields
```

Hence `kind: hh_rss`: 20 items per query, so the config runs 16 narrow queries
(8 stacks in Ekaterinburg + 6 remote across RF + 2 salary-only slices), and the
dedupe layer collapses the overlap. Verified live: **259 hh postings, 100% with
company and city, 49% with a salary range, 0 errors**. The app registration is
still worth doing later (structured fields, search depth 2000), but nothing in
the pipeline waits for moderation.

### Why not a "mass apply" bot

Volume is not the bottleneck: identical replies convert at 1–2%, targeted ones
at 10–25%. The pipeline is therefore built around **filtering, explaining and
preparing**, with a human approving each outgoing message. Anti-bot limits and
account bans are treated as a design constraint, not an obstacle to work around.

---

## Architecture

```
  sources/                        normalize/                  db/
  ├── feed.py     (RSS)      ─┐   ├── extract.py  (heuristics)  ├── Vacancy
  ├── hh_rss.py   (hh.ru)    ─┼─▶ ├── fingerprint.py            ├── VacancyCluster
  ├── hh_page.py  (hh page)  ─┤   └── dedupe.py   (clusters)    └── SourceRun
  ├── jsonapi.py  (JSON)     ─┤                                 (SQLite, WAL)
  ├── fake.py     (demo)     ─┘
  └── registry.py                     │
                                      ▼
                              enrich.py: page snapshot per cluster
                                      │
                                      ▼
                                cli.py: collect | enrich | feed | stats
```

Everything downstream of `RawVacancy` is source-agnostic: adding a board is a
YAML edit, not a new module.

```yaml
# config/sources.yml
sources:
  - id: hh_ekb_python              # hh.ru search RSS: no app, no token
    kind: hh_rss
    priority: 15                   # lower wins when the same job comes twice
    url: https://hh.ru/search/vacancy/rss?text=python&area=3&professional_role=96&order_by=publication_time

  - id: hh_remote_python
    kind: hh_rss
    priority: 15
    url: https://hh.ru/search/vacancy/rss?text=python&area=113&work_format=REMOTE&professional_role=96
    defaults: {work_format: remote} # the RSS summary carries no work format

  - id: habr_python
    kind: feed
    priority: 20
    url: https://career.habr.com/vacancies/rss?q=python&remote=true

  - id: trudvsem
    kind: jsonapi
    url: https://opendata.trudvsem.ru/api/v1/vacancies
    items_path: results.vacancies
    mapping:
      external_id: vacancy.id
      title: vacancy.job-name
      company: vacancy.company.name
```

---

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

.venv/bin/jobpilot collect             # fetch all enabled sources
.venv/bin/jobpilot enrich --top 40     # hh pages: skills, grade, archive state
.venv/bin/jobpilot feed --limit 20     # deduplicated feed (archived hidden)
.venv/bin/jobpilot shortlist --top 10  # persona-ranked matches with reasons
.venv/bin/jobpilot feed --remote --level middle
.venv/bin/jobpilot stats               # coverage and source health
```

First run against five live sources (Nov 2026): 284 postings fetched,
256 unique clusters, 28 duplicates collapsed, 0 errors. After adding the hh.ru
RSS layer: 545 postings, 392 unique clusters, 153 duplicates collapsed. The first
enrichment pass (Dec 2026): 116 pages fetched, 49 with a skills list, 51 already
archived — i.e. half of what the RSS still advertises is gone.

## Enrichment (hh page)

The RSS summary is ~140 characters: no skills, no grade, no deadline, and an
archived posting still looks fresh. Those fields exist in the SSR vacancy page,
so `jobpilot enrich` fetches one page per **cluster** (not per feed row — the same
job often appears in 2–6 queries) and stores a snapshot.

| Field | Source on the page |
| --- | --- |
| skills | `[data-qa="skills-element"]` list |
| grade | `[data-qa="vacancy-experience"]` ("3–6 лет" → `middle`), meta tag fallback for archived pages |
| full text | `JobPosting.description` in JSON-LD (0.9–4.6 KB vs 140 chars) |
| deadline | `validThrough`, absolute url date → `valid_through` (UTC) |
| liveness | `vacancy-archive-description` / `vacancy-title-archived-text` markers; the words "в архиве" are *not* used — they also appear in live markup |
| salary | `Зарплата: …` in the meta description, plus the gross/net wording |

Politeness policy, learned the hard way: 1 req/s sustained earns **HTTP 403 after
~100 pages**. The default is now one page every two seconds with jitter
(`JOBPILOT_ENRICH_RPS=0.5`), 40 pages per run (`JOBPILOT_ENRICH_TOP`), and the run
**stops at the first 403/429** instead of retrying — the cluster stays
`enriched_at = NULL`, so the next run resumes where this one stopped. No captcha
solving, no proxy rotation.

`feed` hides archived postings unless `--show-archived` is passed.

## Scoring (step 4)

Collection is broad on purpose; relevance is decided locally and **explainably**.
`config/filters.yml` holds the rules (weights, salary target, freshness, geo,
seniority, scam and agency markers), `config/profile.yml` holds the four personas.
`normalize/score.py` only implements them.

| Stage | What it does |
| --- | --- |
| hard filters | archived (`is_active`), `validThrough` in the past, older than `freshness.max_age_days`, scam markers, geo outside `cities_allow` (remote is fine), grade outside `allow`, junior/intern titles without `allow_junior_if.salary_min`, persona-level `exclude` |
| skills (0.45) | `must_have` at 70% + `nice_have` at 30%, matched word-bounded with aliases (`js` ↔ `javascript`, `cpp` ↔ `c++`); **the vacancy title must match one of the persona `target_titles`**, otherwise the component is cut by 40% |
| seniority (0.25) | distance from `seniority.target` (middle = 1.0, one step = 0.6, two = 0.25, unknown = 0.5) |
| salary (0.15) | compared **net of tax**: gross postings are converted (NDFL 13%), `salary.target_min` is the reference, a missing range scores 0.4, a foreign currency 0.5 |
| format (0.15) | remote 1.0, hybrid 0.8, office at home 0.6, office elsewhere 0.1, unknown 0.5 |
| penalties | postings mentioning `agency_markers` keep 90% of the score |

Every score carries `reasons[]` and `gaps[]`, so a decision can be read, not
guessed. A persona can scope a word to the title with `title:` — `python_backend`
excludes `title:qa` but still accepts a backend posting that mentions QA.

```bash
jobpilot feed --score --min-score 0.6      # ranked feed, blockers dropped
jobpilot shortlist --top 10 --explain      # best matches + why / what is missing
jobpilot shortlist --persona js_fullstack  # one persona only
jobpilot show 323                          # full card: fields, scores, reasons
jobpilot open 323                          # open the posting in a browser
```

## Dedupe

The same job usually arrives from several boards with slightly different text,
so hashing alone is not enough:

1. `source + external_id` — the same item seen again is refreshed, not duplicated.
2. **Exact** — `sha256(company | title | description[:1500])` after aggressive
   normalisation (`Python-разработчик` == `python разработчик`).
3. **Fuzzy** — `rapidfuzz.token_set_ratio ≥ 92` on `company + title` inside a
   14-day window; different seniority levels are never merged.
4. Every posting belongs to a `vacancy_cluster` with one **primary** record
   chosen by source priority (company/ATS > curated board > aggregator), so the
   feed shows a job once and keeps the other links as provenance.

## Extraction

Feeds are messy, so fields are recovered heuristically and pinned by tests:

| Field | How |
| --- | --- |
| salary | currency must be adjacent to the number; rejects `6-12міс`, `5-8 %`, implausible amounts |
| company | RSS `<author>`, `Компания «X» ищет`, `Role → Company`, hh label `Вакансия компании:` |
| level | lead / senior / middle / junior / intern keyword rules |
| format | remote / hybrid / office |
| city | `City, Россия` patterns, hh label `Регион:` |
| language | ru / uk / en by character statistics |
| refs | `hh:123`, `habr:1000170506`, … extracted for cross-source linking |

hh.ru summaries are `Label: value` blocks whose line breaks are already collapsed
by the time they reach us, so `parse_labeled_block` splits them by the *next known
label* instead of by newlines: `Вакансия компании: X Создана: Y Регион: Z` still
yields three fields.

## Tests

```bash
.venv/bin/pytest
.venv/bin/ruff check src tests
```

## Non-goals

- No HTML scraping by default: RSS and open JSON APIs cover most of the market;
  an SSR page is parsed only when it is the only carrier of structured fields
  (hh vacancy pages: skills, grade, `validThrough`, archive state), one request
  per second per host at most, no bot-challenge bypass. Recorded in
  `docs/DECISIONS.md`.
- No mass automated applications, no proxy rotation, no fake accounts.
- No credentials in the database: tokens live in `.env` (git-ignored).

## License

MIT — see [LICENSE](LICENSE).
