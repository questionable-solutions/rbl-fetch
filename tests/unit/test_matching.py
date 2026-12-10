"""Matching rules (spec.md §5.3) and number comparison."""

from __future__ import annotations

from rbl_fetch.config.models import QualifiedType
from rbl_fetch.matching import match_types, normalize, numbers_relation


def qtype(**overrides: object) -> QualifiedType:
    base: dict[str, object] = {
        "department": "fstec",
        "type_id": "tzki",
        "license_type": "fstec.tzki",
        "title": "ТЗКИ",
        "department_title": "ФСТЭК России",
        "required": True,
        "authority_any": ("ФСТЭК", "экспортному контролю"),
        "activity_all": ("техническая защита",),
        "activity_any": (),
        "activity_none": ("государственной тайны",),
        "lag_grace_days": 10,
    }
    base.update(overrides)
    return QualifiedType.model_validate(base)


def test_normalize_collapses_case_quotes_and_yo() -> None:
    assert normalize("  ПАО «Ёлка»  ") == 'пао "елка"'


def test_department_gate_blocks_unknown_authority() -> None:
    assert match_types([qtype()], "Роскомнадзор", ["техническая защита"]) == []


def test_activity_rules_are_applied() -> None:
    licence = qtype()
    matched = match_types(
        [licence], "ФСТЭК России", ["Техническая защита конфиденциальной информации"]
    )
    assert [item.license_type for item in matched] == ["fstec.tzki"]
    blocked = match_types([licence], "ФСТЭК России", ["техническая защита государственной тайны"])
    assert blocked == []


def test_type_may_override_department_patterns() -> None:
    licence = qtype(authority_any=("МЧС",))
    assert match_types([licence], "ФСТЭК России", ["техническая защита"]) == []
    assert match_types([licence], "МЧС России", ["техническая защита"]) == [licence]


def test_several_types_in_one_department() -> None:
    first = qtype()
    second = qtype(type_id="szki", license_type="fstec.szki", activity_all=("разработка",))
    matched = match_types(
        [first, second], "ФСТЭК России", ["разработка и производство средств защиты"]
    )
    assert [item.license_type for item in matched] == ["fstec.szki"]


def test_numbers_relation() -> None:
    assert numbers_relation("Л050-00101-25/00012345", "Л050-00101-25/00012345") == "equal"
    assert numbers_relation("02970", "Л050-02970") == "substring"
    assert numbers_relation("АК-25-000123", "Л050-00101") == "different"
    assert numbers_relation(None, "Л050-00101") == "different"
