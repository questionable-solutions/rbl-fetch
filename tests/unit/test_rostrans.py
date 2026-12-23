"""Rостранснадзор cards are parsed from recorded HTML without network access."""

from __future__ import annotations

from pathlib import Path

import pytest
import respx

from rbl_fetch.registries.base import ExtractRequest, RegistrySchemaMismatch
from rbl_fetch.registries.rostrans import DEFAULT_URL, RostransLookupAdapter, parse_card

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "rostrans_card_example.html"


def test_parse_card_normalizes_fields_and_status() -> None:
    card = parse_card(FIXTURE.read_bytes())

    assert card["inn"] == "0000000000"
    assert card["rd_id"] == "1100000000"
    assert card["erul"] == "Л000-00000-00/00000000"
    assert card["issued_at"] == "2012-11-22"
    assert card["status"] == "active"
    assert card["registry_version"] == "7.0"
    assert card["works"] == ["Погрузка опасных грузов"]


@pytest.mark.parametrize(
    ("caption", "expected"),
    [("Приостановлена", "suspended"), ("Прекращена", "terminated"), ("Неизвестно", "unknown")],
)
def test_parse_card_statuses(caption: str, expected: str) -> None:
    payload = FIXTURE.read_text(encoding="utf-8").replace("Действует", caption)

    assert parse_card(payload.encode())["status"] == expected


def test_parse_card_rejects_changed_markup() -> None:
    with pytest.raises(RegistrySchemaMismatch, match="wire:initial-data"):
        parse_card(b"<html>changed</html>")


@respx.mock
def test_extract_returns_document_without_writing_files() -> None:
    url = f"{DEFAULT_URL}?rdId=1100000000"
    route = respx.get(url).respond(content=FIXTURE.read_bytes())
    adapter = RostransLookupAdapter()

    document = adapter.extract(
        ExtractRequest(
            inn="0000000000",
            license_type="rostrans.prr_port",
            rd_id="1100000000",
            user_agent="rbl-fetch tests (+test@example.com)",
        )
    )

    assert route.called
    assert document.document_form == "card"
    assert document.payload_kind == "html"
    assert document.source.url == url
    assert document.status == "active"
