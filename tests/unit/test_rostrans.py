"""Ространснадзор card adapter (Приложение E): status, version, ownership fields, no network."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

import httpx
import pytest

from rbl_fetch.registries.base import (
    ExtractRequest,
    RegistrySchemaMismatch,
    RegistryUnavailable,
)
from rbl_fetch.registries.rostrans import RostransLookupAdapter, _record_of, _wire_json

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CARD = FIXTURES / "rostrans_card_example.html"
WIRE = re.compile(r'wire:initial-data="([^"]+)"')


def card(**overrides: object) -> bytes:
    """Base fixture with selected fields replaced (used for the variants of §13)."""
    page = CARD.read_text(encoding="utf-8")
    match = WIRE.search(page)
    assert match is not None
    payload = json.loads(html.unescape(match.group(1)))
    payload["serverMemo"]["data"]["docsList"][0].update(overrides)
    attribute = html.escape(json.dumps(payload, ensure_ascii=False), quote=True)
    return page.replace(match.group(1), attribute).encode("utf-8")


def request(rd_id: str | None = "1100000000") -> ExtractRequest:
    return ExtractRequest(
        inn="0000000000",
        license_type="rostrans.prr_port",
        department="rostrans",
        type_id="prr_port",
        rd_id=rd_id,
        expected_erul="000000",
        expected_number="000000",
    )


def adapter(payload: bytes, status: int = 200) -> RostransLookupAdapter:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=payload)

    return RostransLookupAdapter(
        user_agent="rbl-fetch/0.3 (+licensing@example.com)",
        transport=httpx.MockTransport(handler),
    )


def test_extract_returns_the_card_record() -> None:
    document = adapter(card()).extract(request())

    assert document.document_form == "card"
    assert document.payload_kind == "html"
    assert document.rd_id == "1100000000"
    assert document.erul == "Л000-00000-00/00000000"
    assert document.number == "000000"
    assert document.series == "МР-0"
    assert document.status == "active"
    assert document.status_caption == "Действует"
    assert document.registry_version == "7.0"
    assert document.license_date == "2012-11-22"
    assert document.valid_to == "бессрочно"
    assert document.company_inn == "0000000000"
    assert len(document.works) == 2
    assert document.addresses == ["г. Примерск, ул. Портовая, д. 1"]
    assert document.authority == "МТУ Ространснадзора по ДФО"
    assert document.source.sha256
    assert document.source.url is not None and document.source.url.endswith(
        "rdId=1100000000"
    )
    assert document.source.published_at is None


@pytest.mark.parametrize(
    ("caption", "status"),
    [
        ("Приостановлена", "suspended"),
        ("Прекращена", "terminated"),
        ("Действие прекращено", "terminated"),
        ("Неведомая формулировка", "unknown"),
    ],
)
def test_status_is_mapped_not_guessed(caption: str, status: str) -> None:
    document = adapter(card(foreignDocstatusCaption=caption)).extract(request())

    assert document.status_caption == caption
    assert document.status == status


def test_missing_wire_attribute_is_schema_mismatch() -> None:
    with pytest.raises(RegistrySchemaMismatch):
        adapter(b"<html><body>no livewire here</body></html>").extract(request())


def test_missing_required_field_is_schema_mismatch() -> None:
    with pytest.raises(RegistrySchemaMismatch):
        adapter(card(ActivityName="")).extract(request())
    with pytest.raises(RegistrySchemaMismatch):
        adapter(card(ErulNumber="", RDNumber="")).extract(request())


def test_missing_rd_id_never_touches_the_network() -> None:
    with pytest.raises(RegistryUnavailable) as excinfo:
        adapter(b"unreachable").extract(request(rd_id=None))
    assert "rd_id_missing" in str(excinfo.value)


def test_http_error_is_unavailable() -> None:
    with pytest.raises(RegistryUnavailable):
        adapter(b"", status=503).extract(request())


def test_lookup_adapter_does_not_claim_reconciliation() -> None:
    from rbl_fetch.registries.base import RegistryContext

    lookup = RostransLookupAdapter()
    assert lookup.reconcile_supported is False
    assert lookup.lookup("0000000000") == []
    with pytest.raises(RegistryUnavailable):
        lookup.prepare(
            RegistryContext(
                inn_scope=frozenset({"0000000000"}),
                cache_dir=Path("/tmp"),
                offline=True,
                refresh=False,
                max_bytes=10_000_000,
                timeout_s=10.0,
                user_agent="rbl-fetch/0.3",
                refresh_h=24,
                max_age_h=48,
            )
        )


def test_record_parser_tolerates_extra_keys() -> None:
    payload = _wire_json(card(Extra="x"))
    assert _record_of(payload)["rdId"] == "1100000000"
