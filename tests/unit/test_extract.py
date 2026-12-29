from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from pypdf import PageObject

from rbl_fetch.extract import (
    ExtractParseError,
    _build_records,
    _fields,
    _Line,
    _page_layout_lines,
    parse_extract,
    parse_pdf,
)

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


def test_table_with_separate_field_ordinals() -> None:
    lines = [
        _Line(0, 500, 510, 301.6, "1"),
        _Line(0, 480, 490, 68, "52"),
        _Line(0, 480, 490, 93.4, "Серия и номер лицензии"),
        _Line(0, 480, 490, 323.9, "МР-4 000544"),
        _Line(0, 460, 470, 68, "53"),
        _Line(0, 460, 470, 93.4, "Дата лицензии"),
        _Line(0, 460, 470, 323.9, "22.11.2012"),
        _Line(0, 440, 450, 68, "54"),
        _Line(0, 440, 450, 93.4, "Наименование лицензируемого вида"),
        _Line(0, 428, 438, 93.4, "деятельности, на который выдана лицензия"),
        _Line(0, 440, 450, 323.9, "Погрузочно-разгрузочная деятельность"),
        _Line(0, 428, 438, 323.9, "применительно к опасным грузам в морских портах"),
        _Line(0, 400, 410, 68, "55"),
        _Line(0, 400, 410, 93.4, "Наименование лицензирующего органа"),
        _Line(0, 400, 410, 323.9, "Дальневосточное управление"),
        _Line(0, 388, 398, 323.9, "государственного морского надзора"),
    ]

    fields, ordinals = _fields(lines)
    records = _build_records(fields, ordinals)

    assert len(records) == 1
    assert records[0].number == "МР-4 000544"
    assert records[0].issued_at == "2012-11-22"
    assert records[0].activity.endswith("опасным грузам в морских портах")
    assert records[0].authority == "Дальневосточное управление государственного морского надзора"


def test_zero_origin_page_number_is_not_a_record_boundary() -> None:
    page = Mock(spec=PageObject)

    def extract_text(*, visitor_text: Callable[..., None]) -> None:
        visitor_text("29", [1, 0, 0, 1, 0, 0], [1, 0, 0, 1, 0, 0], None, 10)
        visitor_text("52", [1, 0, 0, 1, 68, 700], [1, 0, 0, 1, 0, 0], None, 10)

    page.extract_text.side_effect = extract_text

    lines = _page_layout_lines(page, 0)

    assert [line.text for line in lines] == ["52"]
