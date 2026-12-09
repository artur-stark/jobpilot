"""Step 4: hard filters and persona scoring.

Rules stay declarative (``config/filters.yml``, ``config/profile.yml``); this
module only implements them. Every number is explainable: a score travels with
its components, human-readable reasons and gaps, so `shortlist` and `show` can
justify a decision instead of presenting a magic float.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from jobpilot.db.models import Vacancy

DEFAULT_WEIGHTS = {"skills": 0.45, "seniority": 0.25, "salary": 0.15, "format": 0.15}
LEVELS = ("intern", "junior", "middle", "senior", "lead")
# salary is compared net of tax; hh marks gross postings with "до вычета налогов"
NDFL = 0.13

# skills are matched on words, not substrings: "c" must not hit inside "crm",
# and aliases keep "js" useful when the posting spells "JavaScript"
_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "cpp": ("c++", "c/c++"),
    "js": ("javascript", "es6"),
    "ts": ("typescript",),
    "node": ("nodejs", "node.js"),
    "next": ("nextjs", "next.js"),
    "postgresql": ("postgres", "psql"),
    "mcu": ("микроконтроллер", "stm32", "esp32"),
    "ci": ("ci/cd", "continuous integration"),
    "k8s": ("kubernetes",),
    "rest": ("rest api", "restful"),
    "qa": ("тестирование",),
}

_EDGE = r"[a-zа-я0-9]"
_SINGLE_C = re.compile(r"(?<![a-zа-я0-9])c(?![a-z0-9+#])")


@dataclass(slots=True)
class Match:
    """One persona's opinion about one vacancy."""

    persona: str
    score: float
    parts: dict[str, float]
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.blockers

    def as_dict(self) -> dict:
        return {
            "persona": self.persona,
            "score": self.score,
            "parts": {key: round(value, 3) for key, value in self.parts.items()},
            "reasons": list(self.reasons),
            "gaps": list(self.gaps),
            "blockers": list(self.blockers),
            "passed": self.passed,
        }


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _normalized(text: str | None) -> str:
    return (text or "").lower().replace("ё", "е")


def vacancy_text(vacancy: Vacancy) -> str:
    return _normalized(
        " ".join(
            [
                vacancy.title or "",
                vacancy.company or "",
                vacancy.description or "",
                " ".join(vacancy.skill_list),
            ]
        )
    )


@lru_cache(maxsize=512)
def _compile(variant: str) -> re.Pattern[str]:
    parts = [re.escape(part) for part in re.split(r"[\s\-_/]+", variant) if part]
    body = r"[\s\-_/]*".join(parts)
    return re.compile(rf"(?<!{_EDGE}){body}(?!{_EDGE})")


def _variants(term: str) -> tuple[str, ...]:
    base = _normalized(term).strip()
    extra = list(_SKILL_ALIASES.get(base, ()))
    for key, values in _SKILL_ALIASES.items():
        if base in values:
            extra.append(key)
    seen: list[str] = []
    for variant in (base, *extra):
        if variant and variant not in seen:
            seen.append(variant)
    return tuple(seen)


def skill_hit(term: str, text: str) -> bool:
    """Word-bounded, alias-aware presence check for one skill term."""
    for variant in _variants(term):
        if variant == "c":
            if _SINGLE_C.search(text):
                return True
            continue
        if _compile(variant).search(text):
            return True
    return False


def blockers(
    vacancy: Vacancy,
    filters: dict,
    *,
    persona: dict | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Hard filters: a non-empty list means the vacancy must not reach the feed."""
    now = now or datetime.now(UTC)
    found: list[str] = []
    text = vacancy_text(vacancy)

    if vacancy.is_active is False:
        found.append("hh: вакансия в архиве")
    valid_through = _aware(vacancy.valid_through)
    if valid_through and valid_through < now:
        found.append(f"срок отклика истёк {valid_through:%d.%m.%Y}")
    max_age = (filters.get("freshness") or {}).get("max_age_days")
    published = _aware(vacancy.published_at)
    if max_age and published and published < now - timedelta(days=max_age):
        found.append(f"опубликовано {published:%d.%m}, старше {max_age} дней")

    for pattern in filters.get("scam_patterns") or []:
        if _normalized(pattern) in text:
            found.append(f"скам-маркер: {pattern}")

    geo = _geo_problem(vacancy, filters)
    if geo:
        found.append(geo)

    grade = _grade_problem(vacancy, filters)
    if grade:
        found.append(grade)

    if persona:
        title_text = _normalized(vacancy.title)
        for word in persona.get("exclude") or []:
            raw = str(word)
            if raw.lower().startswith("title:"):
                # "title:qa" keeps the check narrow: a backend posting that
                # merely mentions QA in its requirements must survive
                term, haystack = raw[6:], title_text
            else:
                term, haystack = raw, text
            if _normalized(term) in haystack:
                found.append(f"персона {persona.get('id')}: исключено «{term}»")
    return found


def _geo_problem(vacancy: Vacancy, filters: dict) -> str | None:
    locations = filters.get("locations") or {}
    cities = [_normalized(city) for city in locations.get("cities_allow") or []]
    city = _normalized(vacancy.city)
    remote = (vacancy.work_format or "").lower() == "remote"
    if remote and locations.get("allow_remote_ru", True):
        return None
    if not cities or not city:
        # an unknown city is not proof of a mismatch: the feed still shows it
        return None
    if city in cities:
        return None
    return f"гео: {vacancy.city} вне cities_allow"


def _grade_problem(vacancy: Vacancy, filters: dict) -> str | None:
    seniority = filters.get("seniority") or {}
    level = (vacancy.experience or "").lower()
    allow = [str(item).lower() for item in seniority.get("allow") or []]
    if level and allow and level not in allow:
        return f"грейд {level} вне allow {'/'.join(allow)}"

    title = _normalized(vacancy.title)
    hits = [
        word for word in seniority.get("exclude_titles") or [] if _normalized(word) in title
    ]
    if not hits:
        return None
    allow_junior = seniority.get("allow_junior_if") or {}
    floor = allow_junior.get("salary_min") or 0
    whitelist = [_normalized(name) for name in allow_junior.get("company_whitelist") or []]
    if _normalized(vacancy.company) in whitelist:
        return None
    if floor and (vacancy.salary_from or 0) >= floor:
        return None
    reason = f"грейд: «{hits[0]}»"
    if floor:
        reason += f" без вилки от {floor:,} ₽".replace(",", " ")
    return reason


def _skills_part(
    vacancy: Vacancy, persona: dict, text: str
) -> tuple[float, list[str], list[str]]:
    must = [str(term) for term in persona.get("must_have") or []]
    nice = [str(term) for term in persona.get("nice_have") or []]
    hits_must = [term for term in must if skill_hit(term, text)]
    hits_nice = [term for term in nice if skill_hit(term, text)]

    if must and nice:
        value = 0.7 * len(hits_must) / len(must) + 0.3 * len(hits_nice) / len(nice)
    elif must:
        value = len(hits_must) / len(must)
    elif nice:
        value = len(hits_nice) / len(nice)
    else:
        value = 0.5

    reasons: list[str] = []
    gaps: list[str] = []
    title = title_hit(vacancy, persona)
    # shared keywords are not relevance: a QA posting also lists python and git
    if title:
        reasons.append(f"название подходит: «{title}»")
    else:
        value *= 0.6
        gaps.append("название не из целевых для персоны")

    if hits_must:
        reasons.append(
            f"навыки: {', '.join(hits_must)} ({len(hits_must)}/{len(must)} обязательных)"
        )
    if hits_nice:
        reasons.append(f"плюсы: {', '.join(hits_nice[:6])}")
    missing_must = [term for term in must if term not in hits_must]
    missing_nice = [term for term in nice if term not in hits_nice]
    if missing_must:
        gaps.append(f"нет обязательного: {', '.join(missing_must)}")
    if missing_nice and len(missing_nice) < len(nice):
        gaps.append(f"нет желательного: {', '.join(missing_nice[:4])}")
    if vacancy.enriched_at is None:
        gaps.append("навыки не собраны со страницы (jobpilot enrich)")
    return value, reasons, gaps


_TITLE_STOP = {"по", "и", "в", "на", "с", "для", "или", "the", "of", "and"}


def title_hit(vacancy: Vacancy, persona: dict) -> str | None:
    """The persona target title this vacancy matches (2/3 of its words), if any."""
    title = _normalized(vacancy.title).replace("-", " ")
    for target in persona.get("target_titles") or []:
        tokens = [
            token
            for token in re.split(r"[\s/\-]+", _normalized(target))
            if token and token not in _TITLE_STOP
        ]
        if not tokens:
            continue
        hits = sum(1 for token in tokens if token in title)
        if hits / len(tokens) >= 0.6:
            return str(target)
    return None


def _seniority_part(vacancy: Vacancy, filters: dict) -> tuple[float, list[str], list[str]]:
    target = (filters.get("seniority") or {}).get("target") or ["middle"]
    if isinstance(target, str):
        target = [target]
    target_level = _normalized(target[0])
    if target_level not in LEVELS:
        target_level = "middle"
    level = (vacancy.experience or "").lower()
    if level not in LEVELS:
        return 0.5, [], ["грейд не указан"]

    distance = abs(LEVELS.index(level) - LEVELS.index(target_level))
    value = {0: 1.0, 1: 0.6, 2: 0.25}.get(distance, 0.1)
    if distance == 0:
        return value, [f"грейд {level} — целевой"], []
    direction = "выше" if LEVELS.index(level) > LEVELS.index(target_level) else "ниже"
    return value, [], [f"грейд {level} {direction} целевого {target_level}"]


def _salary_part(vacancy: Vacancy, filters: dict) -> tuple[float, list[str], list[str]]:
    target_min = int((filters.get("salary") or {}).get("target_min") or 0)
    if not (vacancy.salary_from or vacancy.salary_to):
        return 0.4, [], ["зарплата не указана"]
    currency = (vacancy.currency or "RUB").upper()
    if currency != "RUB":
        return 0.5, [], [f"валюта {currency}: курс не учтён"]

    amount = vacancy.salary_from or vacancy.salary_to or 0
    gross = vacancy.salary_gross is True
    net = round(amount * (1 - NDFL)) if gross else amount
    note = f"{net:,} ₽ на руки".replace(",", " ")
    if gross:
        note += f" (из {amount:,} gross)".replace(",", " ")

    if not target_min:
        return 0.8, [f"вилка {note}"], []
    if net >= target_min:
        return 1.0, [f"вилка {note} ≥ ориентира"], []
    if net >= target_min * 0.8:
        gap = f"чуть ниже ориентира {target_min:,} ₽".replace(",", " ")
        return 0.7, [f"вилка {note}"], [gap]
    gap = f"вилка {note} ниже ориентира {target_min:,} ₽".replace(",", " ")
    return max(0.0, round(0.6 * net / target_min, 3)), [], [gap]


def _format_part(vacancy: Vacancy, filters: dict) -> tuple[float, list[str], list[str]]:
    fmt = (vacancy.work_format or "").lower()
    home = _normalized((filters.get("locations") or {}).get("home_city"))
    city = _normalized(vacancy.city)
    if fmt == "remote":
        return 1.0, ["удалённо"], []
    if fmt == "hybrid":
        return 0.8, ["гибрид"], []
    if fmt == "office":
        if home and home in city:
            return 0.6, ["офис в домашнем городе"], []
        return 0.1, [], ["офис вне домашнего города"]
    return 0.5, [], ["формат не указан"]


def evaluate(
    vacancy: Vacancy,
    personas: list[dict],
    filters: dict,
    *,
    now: datetime | None = None,
    persona: str | None = None,
) -> list[Match]:
    """Score one vacancy against every persona (or a single one)."""
    raw_weights = filters.get("weights") or {}
    weights = {**DEFAULT_WEIGHTS, **{key: float(value) for key, value in raw_weights.items()}}
    text = vacancy_text(vacancy)
    selected = [item for item in personas if not persona or item.get("id") == persona]

    agency = _agency_marker(vacancy, filters)
    matches: list[Match] = []
    for item in selected:
        skills, skills_reasons, skills_gaps = _skills_part(vacancy, item, text)
        seniority, seniority_reasons, seniority_gaps = _seniority_part(vacancy, filters)
        salary, salary_reasons, salary_gaps = _salary_part(vacancy, filters)
        fmt, format_reasons, format_gaps = _format_part(vacancy, filters)
        parts = {"skills": skills, "seniority": seniority, "salary": salary, "format": fmt}
        score = sum(weights.get(key, 0.0) * value for key, value in parts.items())
        gaps = [*skills_gaps, *salary_gaps, *seniority_gaps, *format_gaps]
        if agency:
            score *= 0.9
            gaps.append(f"агентство: «{agency}» (−10%)")
        matches.append(
            Match(
                persona=str(item.get("id") or "persona"),
                score=round(score, 3),
                parts=parts,
                reasons=[*skills_reasons, *salary_reasons, *seniority_reasons, *format_reasons],
                gaps=gaps,
                blockers=blockers(vacancy, filters, persona=item, now=now),
            )
        )
    return matches


def _agency_marker(vacancy: Vacancy, filters: dict) -> str | None:
    """Agency postings are kept but score lower: the employer is not the poster."""
    blob = _normalized(f"{vacancy.company or ''} {vacancy.description or ''}")
    for marker in filters.get("agency_markers") or []:
        if _normalized(marker) in blob:
            return str(marker)
    return None


def best(matches: list[Match], personas: list[dict]) -> Match | None:
    """The strongest persona that is not blocked; persona weight breaks ties."""
    weights = {str(item.get("id")): float(item.get("weight") or 1.0) for item in personas}
    passed = [match for match in matches if match.passed]
    if not passed:
        return None
    return max(passed, key=lambda match: (match.score, weights.get(match.persona, 1.0)))



