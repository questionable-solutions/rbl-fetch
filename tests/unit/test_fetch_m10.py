from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

import rbl_fetch.pipeline as pipeline
from rbl_fetch import RblClient, RunStatus, fetch_all, reconcile_company
from rbl_fetch.cli import EXIT_OK, main
from rbl_fetch.config import ConfigError
from rbl_fetch.egrul import SearchRow
from rbl_fetch.registries.rostrans import DEFAULT_URL

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class FakeEgrulClient:
    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self) -> FakeEgrulClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def search(self, inn: str) -> SearchRow:
        return SearchRow(inn=inn, ogrn="", name="ПАО «Тест»", token="row")

    def download(self, row: SearchRow) -> bytes:
        return (FIXTURES / "egrul_extract_synthetic.pdf").read_bytes()


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "rbl.yaml"
    path.write_text(
        f"""version: 2
run:
  output_dir: {tmp_path}
  user_agent: "rbl-fetch tests (+test@example.com)"
events:
  path: {tmp_path}/_events
  schema_version: 3
companies:
  - id: company-a
    name: 'ПАО «Тест»'
    inn: "2540000000"
    license_types: [rostrans.prr_port]
    registry_refs:
      - {{license_type: rostrans.prr_port, rd_id: "1100000000"}}
license_types:
  rostrans:
    title: "Ространснадзор"
    authority_any: ["Ространснадзор"]
    registry:
      adapter: rostrans_lookup
      extract: {{enabled: true, form: card}}
    types:
      prr_port:
        title: "ПРР"
        activity_all: ["погрузочно-разгрузочная деятельность"]
""",
        encoding="utf-8",
    )
    return path


@respx.mock
def test_fetch_stores_one_egrul_and_registry_card_idempotently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    card = card.replace("0000000000", "2540000000")
    route = respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(content=card.encode())
    config = _config(tmp_path)

    first = fetch_all(config, emit_mode="file")
    second = fetch_all(config, emit_mode="file")

    assert first.status is RunStatus.SUCCESS
    assert second.status is RunStatus.SUCCESS
    assert first.event["schema_version"] == 3
    assert first.event["companies"][0]["registry_extracts"][0]["status"] == "active"
    assert second.event["companies"][0]["extract"]["stored"] is False
    assert second.event["companies"][0]["registry_extracts"][0]["stored"] is False
    assert route.call_count == 2

    egrul = list((tmp_path / "company-a").glob("*.pdf"))
    cards = list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.json"))
    html = list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.html"))
    assert len(egrul) == len(cards) == len(html) == 1
    pointer = json.loads((tmp_path / "company-a" / "current.json").read_text(encoding="utf-8"))
    assert pointer["kind"] == "egrul"
    assert pointer["schema_version"] == 2

    state = json.loads((tmp_path / "_state" / "company-a.json").read_text(encoding="utf-8"))
    assert state["schema_version"] == 3
    assert state["registry_extracts"][0]["status"] == "active"
    assert (tmp_path / "_manifests" / f"{first.event['run_id']}.json").is_file()

    reconciled = reconcile_company(config, "company-a", emit_mode="file")
    licence = reconciled.event["companies"][0]["licenses"][0]
    assert licence["registry"]["status"] == "active"
    assert licence["verdict"] == "registry_only"
    assert route.call_count == 2


@respx.mock
def test_no_extracts_preserves_registry_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    route = respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(
        content=card.replace("0000000000", "2540000000").encode()
    )
    config = _config(tmp_path)
    fetch_all(config, emit_mode="file")
    calls = route.call_count

    result = fetch_all(config, emit_mode="file", include_extracts=False)

    assert route.call_count == calls
    assert result.event["companies"][0]["registry_extracts"] == []
    stored = json.loads((tmp_path / "_state" / "company-a.json").read_text(encoding="utf-8"))
    assert len(stored["registry_extracts"]) == 1


def test_pdf_extract_stores_document_and_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    config = _config(tmp_path)
    pdf_dir = tmp_path / "incoming"
    pdf_dir.mkdir()
    (pdf_dir / "2540000000_rostrans_prr_port.pdf").write_bytes(b"%PDF-1.7 registry")
    (pdf_dir / "2540000000_rostrans_prr_port_old.pdf").write_bytes(b"%PDF-1.7 old")
    config.write_text(
        config.read_text(encoding="utf-8").replace("form: card}", f"form: pdf, path: {pdf_dir}}}"),
        encoding="utf-8",
    )

    result = fetch_all(config, emit_mode="file")

    entry = result.event["companies"][0]["registry_extracts"][0]
    assert entry["document_form"] == "pdf"
    assert entry["stored"] is True
    assert list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.json"))
    assert not list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.html"))


def test_missing_rd_id_is_partial_and_does_not_create_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    config = _config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            '    registry_refs:\n      - {license_type: rostrans.prr_port, rd_id: "1100000000"}\n',
            "",
        ),
        encoding="utf-8",
    )

    result = fetch_all(config, emit_mode="file")

    assert result.status is RunStatus.PARTIAL
    company = result.event["companies"][0]
    assert company["status"] == "partial"
    assert company["registry_extracts"][0]["reason"] == "rd_id_missing"
    assert not list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.json"))


@respx.mock
def test_extract_mismatch_keeps_previous_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    card = card.replace("0000000000", "2540000000")
    respx.get(f"{DEFAULT_URL}?rdId=1100000000").mock(
        side_effect=[
            httpx.Response(200, content=card.encode()),
            httpx.Response(
                200,
                content=card.replace("Л000-00000-00/00000000", "Л999-99999-99/99999999").encode(),
            ),
        ]
    )
    config = _config(tmp_path)
    fetch_all(config, emit_mode="file")

    result = fetch_all(config, emit_mode="file")

    assert result.status is RunStatus.PARTIAL
    entry = result.event["companies"][0]["registry_extracts"][0]
    assert entry["reason"] == "extract_mismatch"
    cards = list((tmp_path / "company-a").glob("rostrans/prr_port/*/*.card.json"))
    assert len(cards) == 1
    assert "Л000-00000-00/00000000" in cards[0].read_text(encoding="utf-8")


@respx.mock
def test_single_registry_extract_has_independent_paths_and_no_egrul(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class UnexpectedEgrulClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("EGRUL must not be requested")

    monkeypatch.setattr(pipeline, "EgrulClient", UnexpectedEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    route = respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(
        content=card.replace("0000000000", "2540000000").encode()
    )
    config = _config(tmp_path)
    output_dir = tmp_path / "one-off"
    events_dir = tmp_path / "operation-events"
    client = RblClient.from_config(config)

    result = client.fetch_registry_extract(
        "company-a",
        "rostrans.prr_port",
        output_dir=output_dir,
        events_dir=events_dir,
        emit_mode="file",
        layout="documents/{company_id}/{department}/{license_type}/{year}",
    )

    assert result.status is RunStatus.SUCCESS
    assert result.summary["operation"] == "fetch_registry_extract"
    assert route.call_count == 1
    cards = list(output_dir.glob("documents/company-a/rostrans/prr_port/*/*.card.json"))
    assert len(cards) == 1
    assert not (tmp_path / "_state").exists()
    assert not (tmp_path / "_events").exists()
    assert len(list(events_dir.rglob("*.json"))) == 1
    state_path = output_dir / "_state" / "company-a.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["last_extract"] is None
    assert state["last_run_id"] is None
    assert state["registry_extracts"][0]["rd_id"] == "1100000000"

    report_dir = tmp_path / "single-report"
    before = state_path.read_bytes()
    reconciled = client.reconcile_license(
        "company-a",
        "rostrans.prr_port",
        output_dir=output_dir,
        cache_dir=tmp_path / "unused-cache",
        report_dir=report_dir,
        events_dir=tmp_path / "reconcile-events",
        emit_mode="file",
        offline=True,
    )

    row = reconciled.event["companies"][0]["licenses"][0]
    assert reconciled.event["operation"] == "reconcile_license"
    assert reconciled.event["companies"][0]["status"] == "no_baseline"
    assert row["verdict"] == "no_egrul_state"
    assert row["rd_id"] == "1100000000"
    assert len(list(report_dir.rglob("*.json"))) == 1
    assert len(list(report_dir.rglob("*.csv"))) == 1
    assert state_path.read_bytes() == before
    assert route.call_count == 1


@respx.mock
def test_atomic_operations_preserve_egrul_and_registry_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipeline, "EgrulClient", FakeEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    route = respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(
        content=card.replace("0000000000", "2540000000").encode()
    )
    client = RblClient.from_config(_config(tmp_path))

    first = client.fetch_registry_extract("company-a", "rostrans.prr_port", emit_mode="file")
    egrul = client.fetch_egrul("company-a", emit_mode="file")
    second = client.fetch_registry_extract("company-a", "rostrans.prr_port", emit_mode="file")

    assert first.status is RunStatus.SUCCESS
    assert egrul.event["operation"] == "fetch_egrul"
    assert egrul.event["companies"][0]["registry_extracts"] == []
    assert second.event["companies"][0]["registry_extracts"][0]["stored"] is False
    assert route.call_count == 2
    state = json.loads((tmp_path / "_state" / "company-a.json").read_text(encoding="utf-8"))
    assert state["last_run_id"] == egrul.event["run_id"]
    assert state["last_extract"]["path"] == egrul.event["companies"][0]["extract"]["path"]
    assert len(state["registry_extracts"]) == 1

    before = (tmp_path / "_state" / "company-a.json").read_bytes()
    reconciled = client.reconcile_license(
        "company-a",
        "rostrans.prr_port",
        report_dir=tmp_path / "reports",
        emit_mode="file",
        offline=True,
    )
    assert len(reconciled.event["companies"][0]["licenses"]) == 1
    assert reconciled.event["companies"][0]["licenses"][0]["verdict"] == "registry_only"
    assert (tmp_path / "_state" / "company-a.json").read_bytes() == before
    assert route.call_count == 2


@respx.mock
def test_rd_id_disambiguates_atomic_fetch_and_reconcile(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            '      - {license_type: rostrans.prr_port, rd_id: "1100000000"}\n',
            '      - {license_type: rostrans.prr_port, rd_id: "1100000000"}\n'
            '      - {license_type: rostrans.prr_port, rd_id: "2200000000"}\n',
        ),
        encoding="utf-8",
    )
    card = (
        (FIXTURES / "rostrans_card_example.html")
        .read_text(encoding="utf-8")
        .replace("0000000000", "2540000000")
    )
    respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(content=card.encode())
    respx.get(f"{DEFAULT_URL}?rdId=2200000000").respond(
        content=card.replace('"rdId":"1100000000"', '"rdId":"2200000000"').encode()
    )
    client = RblClient.from_config(config)

    with pytest.raises(ConfigError, match="ambiguous_registry_ref"):
        client.fetch_registry_extract("company-a", "rostrans.prr_port")

    client.fetch_registry_extract(
        "company-a", "rostrans.prr_port", rd_id="1100000000", emit_mode="file"
    )
    client.fetch_registry_extract(
        "company-a", "rostrans.prr_port", rd_id="2200000000", emit_mode="file"
    )

    state = json.loads((tmp_path / "_state" / "company-a.json").read_text(encoding="utf-8"))
    assert {item["rd_id"] for item in state["registry_extracts"]} == {
        "1100000000",
        "2200000000",
    }
    assert len(list(tmp_path.glob("company-a/rostrans/prr_port/*/refs/*/*.card.json"))) == 2
    with pytest.raises(ConfigError, match="ambiguous_registry_ref"):
        client.reconcile_license("company-a", "rostrans.prr_port")
    result = client.reconcile_license(
        "company-a",
        "rostrans.prr_port",
        rd_id="2200000000",
        emit_mode="file",
    )
    assert result.event["companies"][0]["licenses"][0]["rd_id"] == "2200000000"


@respx.mock
def test_cli_fetch_extract_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class UnexpectedEgrulClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("EGRUL must not be requested")

    monkeypatch.setattr(pipeline, "EgrulClient", UnexpectedEgrulClient)
    card = (FIXTURES / "rostrans_card_example.html").read_text(encoding="utf-8")
    route = respx.get(f"{DEFAULT_URL}?rdId=1100000000").respond(
        content=card.replace("0000000000", "2540000000").encode()
    )
    code = main(
        [
            "fetch",
            "--config",
            str(_config(tmp_path)),
            "--extract-only",
            "--company",
            "company-a",
            "--license-type",
            "rostrans.prr_port",
            "--output",
            str(tmp_path / "cli-output"),
            "--events",
            str(tmp_path / "cli-events"),
            "--emit",
            "file",
        ]
    )

    assert code == EXIT_OK
    assert route.call_count == 1
    assert len(list((tmp_path / "cli-output").rglob("*.card.json"))) == 1
    assert not list((tmp_path / "cli-output").rglob("*EGRUL*.pdf"))


def test_single_extract_dry_run_does_not_create_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class UnexpectedStorage:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("dry-run must not create storage")

    monkeypatch.setattr(pipeline, "Storage", UnexpectedStorage)
    client = RblClient.from_config(_config(tmp_path))

    result = client.fetch_registry_extract(
        "company-a",
        "rostrans.prr_port",
        output_dir=tmp_path / "dry-output",
        events_dir=tmp_path / "dry-events",
        dry_run=True,
    )

    assert result.status is RunStatus.SUCCESS
    assert result.event["operation"] == "fetch_registry_extract"
    assert result.event["plan"][0]["rd_id"] == "1100000000"
    assert not (tmp_path / "dry-output").exists()
    assert not (tmp_path / "dry-events").exists()

    with pytest.raises(ConfigError, match="department.type"):
        client.fetch_registry_extract("company-a", "prr_port", dry_run=True)


def test_single_pdf_accepts_source_and_rd_id_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class UnexpectedEgrulClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("EGRUL must not be requested")

    monkeypatch.setattr(pipeline, "EgrulClient", UnexpectedEgrulClient)
    incoming = tmp_path / "incoming"
    incoming.mkdir()
    (incoming / "2540000000_rostrans_prr_port.pdf").write_bytes(b"%PDF-1.7 registry")
    output_dir = tmp_path / "pdf-output"
    client = RblClient.from_config(_config(tmp_path))

    result = client.fetch_registry_extract(
        "company-a",
        "rostrans.prr_port",
        rd_id="external-ref",
        form="pdf",
        extract_path=incoming,
        output_dir=output_dir,
        emit_mode="file",
    )

    entry = result.event["companies"][0]["registry_extracts"][0]
    assert entry["document_form"] == "pdf"
    assert entry["rd_id"] == "external-ref"
    state = json.loads((output_dir / "_state" / "company-a.json").read_text(encoding="utf-8"))
    assert state["registry_extracts"][0]["rd_id"] == "external-ref"
