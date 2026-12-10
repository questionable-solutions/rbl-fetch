"""Extract parser: real table layout, simple layout and the text fallback (spec.md §5.2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rbl_fetch.extract import ExtractParseError, parse_extract, parse_pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"

TEXT = """ВЫПИСКА ИЗ ЕГРЮЛ
ОГРН 1022500000000
ИНН 2540000000
Сведения о лицензиях

Серия и номер лицензии
Л050-00101-25/00012345
Дата лицензии
08.12.2026
Дата начала действия лицензии
08.12.2026
Дата окончания действия лицензии
бессрочно
Наименование лицензируемого вида деятельности
Разработка и производство средств защиты конфиденциальной информации
Наименование лицензирующего органа
ФСТЭК России
Номер и дата приказа
328-л от 30.08.2023

Серия и номер лицензии
АК-25-000123
Дата лицензии
14.03.2025
Наименование лицензируемого вида деятельности
Перевозки пассажиров и иных лиц автобусами
Наименование лицензирующего органа
Ространснадзор

Сведения о филиалах
Филиал в г. Москва
"""


def test_text_layout() -> None:
    parsed = parse_extract(TEXT)

    assert parsed.has_section is True
    assert [item.number for item in parsed.licences] == ["Л050-00101-25/00012345", "АК-25-000123"]
    first = parsed.licences[0]
    assert first.issued_at == "2026-12-08"
    assert first.valid_to == "бессрочно"
    assert first.authority == "ФСТЭК России"
    assert first.order == "328-л от 30.08.2023"
    assert all("Москва" not in item.activity for item in parsed.licences)


def test_missing_section_is_not_an_error() -> None:
    parsed = parse_extract("ВЫПИСКА ИЗ ЕГРЮЛ\nСведения о видах экономической деятельности\n")

    assert parsed.has_section is False
    assert parsed.licences == ()


def test_record_without_authority_fails() -> None:
    broken = TEXT.replace("Наименование лицензирующего органа\nФСТЭК России", "")
    with pytest.raises(ExtractParseError):
        parse_extract(broken)


def test_table_pdf_fixture() -> None:
    parsed = parse_pdf((FIXTURES / "egrul_extract_table.pdf").read_bytes())

    assert parsed.has_section is True
    assert [item.number for item in parsed.licences] == ["Л050-00101-25/00012345", "АК-25-000123"]
    first = parsed.licences[0]
    assert first.issued_at == "2026-12-08"
    assert first.valid_to == "бессрочно"
    assert first.authority == "ФСТЭК России"
    assert "конфиденциальной" in first.activity
    second = parsed.licences[1]
    assert second.authority == "Ространснадзор"
    assert second.issued_at == "2025-03-14"


def test_simple_pdf_falls_back_to_text_layout() -> None:
    parsed = parse_pdf((FIXTURES / "egrul_extract_synthetic.pdf").read_bytes())

    assert [item.number for item in parsed.licences] == [
        "Л050-00101-25/00012345",
        "АК-25-000123",
        "13259 Н",
    ]
    assert parsed.licences[2].authority == "МЧС России"
