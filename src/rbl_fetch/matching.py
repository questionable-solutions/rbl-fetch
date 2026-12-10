"""Licence matching: department gate, then type rules (spec.md §5.3)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from rbl_fetch.config.models import QualifiedType

_QUOTES = str.maketrans({"«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "ё": "е", "Ё": "Е"})


def normalize(text: str) -> str:
    """Lowercase, ё→е, unify quotes, collapse whitespace (spec.md §4.4)."""
    return " ".join(text.translate(_QUOTES).replace("\u00a0", " ").lower().split())


def normalize_number(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(text.replace("№", " ").upper().split()).strip(" .,")


def item_ok(licence: QualifiedType, activity: str) -> bool:
    if licence.activity_all and not all(normalize(p) in activity for p in licence.activity_all):
        return False
    if licence.activity_any and not any(normalize(p) in activity for p in licence.activity_any):
        return False
    return not (
        licence.activity_none and any(normalize(p) in activity for p in licence.activity_none)
    )


def authority_ok(licence: QualifiedType, authority: str) -> bool:
    return any(normalize(pattern) in authority for pattern in licence.authority_any)


def match_types(
    licences: Sequence[QualifiedType],
    authority: str,
    activities: Iterable[str],
) -> list[QualifiedType]:
    """Return every type the record belongs to; departments are gated by ``authority_any`` first."""
    normalized_authority = normalize(authority)
    normalized_activities = [normalize(item) for item in activities if item and item.strip()]
    if not normalized_authority:
        return []
    matched: list[QualifiedType] = []
    for licence in licences:
        if not authority_ok(licence, normalized_authority):
            continue
        if normalized_activities and not any(
            item_ok(licence, item) for item in normalized_activities
        ):
            continue
        matched.append(licence)
    return matched


def numbers_relation(left: str | None, right: str | None) -> str:
    """``equal`` | ``substring`` | ``different`` — used by the reconcile verdicts."""
    one, two = normalize_number(left), normalize_number(right)
    if not one or not two:
        return "different"
    if one == two:
        return "equal"
    if one in two or two in one:
        return "substring"
    return "different"
