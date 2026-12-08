"""Parse an hh.ru vacancy page.

The search RSS used for collection carries a ~140-character summary: no skills,
no grade, no deadline and no liveness signal. The vacancy page is rendered
server-side and embeds schema.org `JobPosting` JSON-LD, so a plain httpx GET is
enough — no API token, no browser, no captcha workaround.

Anchoring: JSON-LD first (schema.org is stable), `data-qa` markers second
(hh keeps them for tests), CSS class names never — they are hashed per build.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

import httpx
from selectolax.lexbor import LexborHTMLParser

from jobpilot.normalize.extract import parse_salary, strip_html

HH_ID = re.compile(r"/vacancy/(\d+)(?=/|[?#]|$)")
_SALARY_IN_META = re.compile(r"Зарплата:\s*([^.]{3,90})")
_EXPERIENCE_IN_META = re.compile(r"Требуемый опыт:\s*([^.]{3,30})")
_EMPLOYMENT_PREFIX = re.compile(r"^Тип занятости\s*")
_GROSS = re.compile(r"до вычета налогов", re.IGNORECASE)
_NET = re.compile(r"на руки", re.IGNORECASE)

# page labels -> our buckets; the en dash is what hh renders
_EXPERIENCE = (
    (re.compile(r"нет опыта|без опыта|no experience", re.IGNORECASE), "intern"),
    (re.compile(r"\b1\s*[–-]\s*3\b"), "junior"),
    (re.compile(r"\b3\s*[–-]\s*6\b"), "middle"),
    (re.compile(r"более\s*6|больше\s*6|\b6\+"), "senior"),
)


@dataclass(slots=True)
class HhPage:
    hh_id: str
    title: str | None = None
    company: str | None = None
    city: str | None = None
    description: str = ""
    skills: list[str] = field(default_factory=list)
    experience_label: str | None = None
    experience: str | None = None
    employment_type: str | None = None
    salary_from: int | None = None
    salary_to: int | None = None
    currency: str | None = None
    salary_gross: bool | None = None
    published_at: datetime | None = None
    valid_through: datetime | None = None
    is_active: bool = True

    def to_json(self) -> str:
        payload = asdict(self)
        payload.pop("description", None)  # the full text lives in Vacancy.description
        return json.dumps(payload, ensure_ascii=False, default=str)


def vacancy_url(hh_id: str) -> str:
    return f"https://hh.ru/vacancy/{hh_id}"


def hh_id_from(value: str | None) -> str | None:
    """Vacancy id from a url (``/vacancy/139600856``) or a bare id."""
    if not value:
        return None
    match = HH_ID.search(value)
    if match:
        return match.group(1)
    return value.strip() if value.strip().isdigit() else None


def fetch_hh_page(client: httpx.Client, hh_id: str, user_agent: str) -> HhPage:
    response = client.get(vacancy_url(hh_id), headers={"User-Agent": user_agent})
    response.raise_for_status()
    return parse_vacancy_page(response.text, hh_id)


def parse_vacancy_page(html: str, hh_id: str) -> HhPage:
    tree = LexborHTMLParser(html)
    page = HhPage(hh_id=hh_id)

    posting = _job_posting(tree)
    if posting:
        page.title = _str(posting.get("title"))
        organization = posting.get("hiringOrganization") or {}
        page.company = _str(organization.get("name"))
        address = (posting.get("jobLocation") or {}).get("address") or {}
        page.city = _str(address.get("addressLocality"))
        page.published_at = _iso(posting.get("datePosted"))
        page.valid_through = _iso(posting.get("validThrough"))
        page.description = strip_html(str(posting.get("description") or ""))

    skills: list[str] = []
    for node in tree.css('[data-qa="skills-element"]'):
        value = (node.text(strip=True) or "").strip()
        if value and value not in skills:
            skills.append(value)
    page.skills = skills[:50]

    experience = tree.css_first('[data-qa="vacancy-experience"]')
    if experience is not None:
        label = (experience.text(strip=True) or "").strip()
        page.experience_label = label or None
        page.experience = _experience(label)
    if page.experience is None:
        # archived postings hide the info block, but the meta tag keeps the grade
        label = _experience_from_meta(tree)
        if label:
            page.experience_label = page.experience_label or label
            page.experience = _experience(label)

    employment = tree.css_first('[data-qa="common-employment-text"]')
    if employment is not None:
        raw = (employment.text(strip=True) or "").strip()
        page.employment_type = _EMPLOYMENT_PREFIX.sub("", raw).replace("·", ", ") or None

    _fill_salary(page, tree)
    page.is_active = not _archive_markers(tree)
    return page


def _archive_markers(tree: LexborHTMLParser) -> set[str]:
    """hh marks an archived posting with dedicated data-qa hooks.

    A plain substring search for "в архиве" is wrong: the phrase also appears
    in the page state of live postings.
    """
    markers: set[str] = set()
    for node in tree.css("[data-qa]"):
        for key, value in node.attributes.items():
            if key == "data-qa" and "archiv" in value.lower():
                markers.add(value)
    return markers


def _job_posting(tree: LexborHTMLParser) -> dict | None:
    for node in tree.css('script[type="application/ld+json"]'):
        raw = node.text() or ""
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        for candidate in data if isinstance(data, list) else [data]:
            if not isinstance(candidate, dict):
                continue
            if candidate.get("@type") == "JobPosting":
                return candidate
            for item in candidate.get("@graph", []) or []:
                if isinstance(item, dict) and item.get("@type") == "JobPosting":
                    return item
    return None


def _fill_salary(page: HhPage, tree: LexborHTMLParser) -> None:
    """hh puts the machine-readable salary into the page description meta tag."""
    chunk = ""
    meta = tree.css_first('meta[name="description"]')
    if meta is not None:
        match = _SALARY_IN_META.search(meta.attributes.get("content") or "")
        chunk = match.group(1) if match else ""
    if not chunk and tree.body is not None:
        visible = tree.body.text(separator=" ") or ""
        match = _SALARY_IN_META.search(visible)
        chunk = match.group(1) if match else ""
    salary = parse_salary(chunk) if chunk else None
    if not salary:
        return
    page.salary_from = salary.get("from")
    page.salary_to = salary.get("to")
    page.currency = salary.get("currency")

    visible = tree.body.text(separator=" ") if tree.body is not None else ""
    if _GROSS.search(visible):
        page.salary_gross = True
    elif _NET.search(visible):
        page.salary_gross = False


def _experience(label: str) -> str | None:
    for pattern, bucket in _EXPERIENCE:
        if pattern.search(label):
            return bucket
    return None


def _experience_from_meta(tree: LexborHTMLParser) -> str | None:
    meta = tree.css_first('meta[name="description"]')
    if meta is None:
        return None
    match = _EXPERIENCE_IN_META.search(meta.attributes.get("content") or "")
    return match.group(1).strip() if match else None


def _iso(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    # hh serves +03:00; store everything in UTC like the rest of the pipeline
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _str(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None
