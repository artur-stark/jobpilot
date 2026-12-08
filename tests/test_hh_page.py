from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from jobpilot.sources.hh_page import hh_id_from, parse_vacancy_page

FIXTURES = Path(__file__).parent / "fixtures"


def parse(name: str, hh_id: str):
    return parse_vacancy_page((FIXTURES / name).read_text(encoding="utf-8"), hh_id)


def test_parses_json_ld_fields() -> None:
    page = parse("hh_page.html", "139600856")
    assert page.title == "Middle Fullstack-разработчик (AI-агенты и веб-приложения)"
    assert page.company == "Neowise"
    assert page.city == "Екатеринбург"
    assert "AI-решения" in page.description
    assert page.published_at == datetime(2026, 11, 18, 6, 48, 53, 172000, tzinfo=UTC)
    assert page.valid_through == datetime(2026, 12, 18, 6, 48, 53, 172000, tzinfo=UTC)


def test_parses_skills_and_grade() -> None:
    page = parse("hh_page.html", "139600856")
    assert page.skills == ["JavaScript", "Git", "TypeScript", "Python", "SQL"]
    assert page.experience_label == "3–6 лет"
    assert page.experience == "middle"
    assert page.employment_type == "Проект или разовое задание, Подработка"


def test_parses_salary_and_gross_flag() -> None:
    page = parse("hh_page.html", "139600856")
    assert (page.salary_from, page.salary_to, page.currency) == (149400, 304600, "RUB")
    assert page.salary_gross is True
    assert page.is_active is True


def test_archived_page_is_detected_by_markers_not_by_text() -> None:
    page = parse("hh_page_archived.html", "138802828")
    assert page.is_active is False
    assert page.title == "C#/.NET-разработчик"
    assert page.city == "Омск"
    assert page.skills == []
    assert (page.salary_from, page.salary_to) == (88900, 123300)
    assert page.salary_gross is False  # "на руки"
    assert page.experience == "junior"  # "1–3 года"


def test_live_page_with_archive_word_in_state_is_still_active() -> None:
    html = (FIXTURES / "hh_page.html").read_text(encoding="utf-8").replace(
        "<body>", "<body><div>Похожие вакансии: некоторые уже в архиве</div>"
    )
    assert parse_vacancy_page(html, "1").is_active is True


def test_hh_id_from_url_and_bare_id() -> None:
    assert hh_id_from("https://hh.ru/vacancy/139600856?from=feed") == "139600856"
    assert hh_id_from("138802828") == "138802828"
    assert hh_id_from("https://career.habr.com/vacancies/1000170506") is None
    assert hh_id_from(None) is None


def test_hh_id_does_not_match_foreign_hex_slugs() -> None:
    # a geekjob url used to yield "6" because /vacancy/6aedd8... starts with a digit
    assert hh_id_from("https://geekjob.ru/vacancy/6aedd8f2b523e253ea076ae4") is None
    assert hh_id_from("https://hh.ru/vacancy/139600856/") == "139600856"
