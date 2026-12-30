from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx

from rbl_fetch import RblClient, RunStatus
from rbl_fetch.registries.base import ExtractRequest, RegistrySchemaMismatch, RegistryUnavailable
from rbl_fetch.registries.mchs import DEFAULT_URL, MchsLookupAdapter, parse_cards

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mchs_card_example.html"
RD_ID = "25-06-2015-003030"
INN = "0000000000"
SEARCH_URL = f"{DEFAULT_URL}?search={INN}"
CARD_URL = f"{DEFAULT_URL}/{RD_ID}"


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "rbl.yaml"
    path.write_text(
        f"""version: 3
run:
  user_agent: "rbl-fetch tests (+test@example.com)"
storage:
  output_root: {tmp_path}
companies:
  - id: vmtp
    name: 'ООО «Тест»'
    inn: "{INN}"
    ogrn: "0000000000000"
    license_types: [mchs.fire]
license_types:
  mchs:
    title: "МЧС России"
    authority_any: ["МЧС России"]
    registry:
      adapter: mchs_lookup
      url: "{DEFAULT_URL}"
      extract: {{enabled: true, form: card}}
    types:
      fire:
        title: "Пожарная безопасность"
        activity_all: ["пожарной безопасности"]
""",
        encoding="utf-8",
    )
    return path


def _request(rd_id: str | None = None, *, expected_erul: str | None = None) -> ExtractRequest:
    return ExtractRequest(
        inn=INN,
        license_type="mchs.fire",
        rd_id=rd_id,
        expected_erul=expected_erul,
        user_agent="rbl-fetch tests (+test@example.com)",
    )


def test_parse_card_normalizes_fields() -> None:
    card = parse_cards(FIXTURE.read_bytes())[0]

    assert card["inn"] == INN
    assert card["rd_id"] == RD_ID
    assert card["erul"] == "Л014-00101-25/00000000"
    assert card["issued_at"] == "2015-06-17"
    assert card["status"] == "active"
    assert card["authority"] == "ГУ МЧС России по Тестовому краю"
    assert len(card["works"]) == 2
    assert card["addresses"] == ["000000, г. Тестовый, ул. Примерная, д. 1"]


def test_parse_card_rejects_changed_markup() -> None:
    with pytest.raises(RegistrySchemaMismatch, match="lacks required fields"):
        parse_cards('<div class="card"><p><span>ИНН:</span> 0000000000</p></div>'.encode())


@respx.mock
def test_extract_searches_by_inn_and_returns_card() -> None:
    search = respx.get(SEARCH_URL).respond(content=FIXTURE.read_bytes())
    card = respx.get(CARD_URL).respond(content=FIXTURE.read_bytes())

    document = MchsLookupAdapter().extract(_request())

    assert search.called and card.called
    assert document.document_form == "card"
    assert document.payload_kind == "html"
    assert document.rd_id == RD_ID
    assert document.status == "active"
    assert document.source.url == CARD_URL


@respx.mock
def test_extract_by_rd_id_skips_search() -> None:
    search = respx.get(SEARCH_URL).respond(content=FIXTURE.read_bytes())
    card = respx.get(CARD_URL).respond(content=FIXTURE.read_bytes())

    document = MchsLookupAdapter().extract(_request(RD_ID))

    assert not search.called
    assert card.called
    assert document.rd_id == RD_ID


@respx.mock
def test_extract_rejects_ambiguous_search_result() -> None:
    payload = FIXTURE.read_text(encoding="utf-8")
    second = payload.replace(RD_ID, "25-06-2015-003031").replace(
        "Л014-00101-25/00000000", "Л014-00101-25/00000001"
    )
    respx.get(SEARCH_URL).respond(content=(payload + second).encode())

    with pytest.raises(RegistryUnavailable, match="extract_ambiguous"):
        MchsLookupAdapter().extract(_request())


@respx.mock
def test_extract_uses_expected_erul_for_ambiguous_search_result() -> None:
    payload = FIXTURE.read_text(encoding="utf-8")
    second = payload.replace(RD_ID, "25-06-2015-003031").replace(
        "Л014-00101-25/00000000", "Л014-00101-25/00000001"
    )
    respx.get(SEARCH_URL).respond(content=(payload + second).encode())
    card = respx.get(CARD_URL).respond(content=FIXTURE.read_bytes())

    document = MchsLookupAdapter().extract(_request(expected_erul="Л014-00101-25/00000000"))

    assert card.called
    assert document.erul == "Л014-00101-25/00000000"


@respx.mock
def test_extract_filters_fuzzy_search_results_by_exact_inn() -> None:
    payload = FIXTURE.read_text(encoding="utf-8").replace(
        "<span>ИНН:</span> 0000000000", "<span>ИНН:</span> 1111111111"
    )
    respx.get(SEARCH_URL).respond(content=payload.encode())

    with pytest.raises(RegistryUnavailable, match="extract_not_found"):
        MchsLookupAdapter().extract(_request())


def test_extract_rejects_invalid_rd_id() -> None:
    with pytest.raises(RegistryUnavailable, match="rd_id_invalid"):
        MchsLookupAdapter().extract(_request("../other"))


@respx.mock
def test_client_fetch_and_offline_reconcile_use_mchs_card(tmp_path: Path) -> None:
    search = respx.get(SEARCH_URL).respond(content=FIXTURE.read_bytes())
    card = respx.get(CARD_URL).respond(content=FIXTURE.read_bytes())
    client = RblClient.from_config(_config(tmp_path))

    result = client.fetch_registry_extract("vmtp", "mchs.fire", emit_mode="file")

    assert result.status is RunStatus.SUCCESS
    entry = result.event["companies"][0]["registry_extracts"][0]
    assert entry["rd_id"] == RD_ID
    assert entry["document_form"] == "card"
    assert entry["status"] == "active"
    assert Path(entry["path"]).is_file()
    assert len(list(tmp_path.glob("vmtp/mchs/fire/*/*.card.html"))) == 1
    state = json.loads((tmp_path / "_state" / "vmtp.json").read_text(encoding="utf-8"))
    assert state["registry_extracts"][0]["rd_id"] == RD_ID

    reconciled = client.reconcile_license("vmtp", "mchs.fire", offline=True, emit_mode="file")

    assert reconciled.event["companies"][0]["licenses"][0]["verdict"] == "no_egrul_state"
    assert search.call_count == card.call_count == 1


@respx.mock
def test_online_reconcile_prepares_mchs_lookup(tmp_path: Path) -> None:
    search = respx.get(SEARCH_URL).respond(content=FIXTURE.read_bytes())
    client = RblClient.from_config(_config(tmp_path))

    result = client.reconcile_license("vmtp", "mchs.fire", emit_mode="file")

    row = result.event["companies"][0]["licenses"][0]
    assert row["verdict"] == "no_egrul_state"
    assert row["registry"]["status"] == "active"
    assert row["registry"]["number"] == "Л014-00101-25/00000000"
    assert search.call_count == 1
