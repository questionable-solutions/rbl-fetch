"""End-to-end `fetch` with a registry extract: EGRUL from the stub, card from a fixture.

No network: ``tests/fixtures/stub_egrul.py`` speaks the documented EGRUL protocol locally and the
Rostransnadzor adapter gets an ``httpx.MockTransport`` over the anonymised card fixture.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

import rbl_fetch.registry_extract as registry_extract
from rbl_fetch.config import load_config
from rbl_fetch.config.models import RegistryCfg
from rbl_fetch.pipeline import run_fetch
from rbl_fetch.registries import build_adapter
from rbl_fetch.registries.base import RegistryAdapter
from rbl_fetch.registries.rostrans import RostransLookupAdapter

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF = FIXTURES / "egrul_extract_synthetic.pdf"
CARD = FIXTURES / "rostrans_card_example.html"


def stub_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("stub_egrul", FIXTURES / "stub_egrul.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_config(
    tmp_path: Path,
    port: int,
    *,
    license_type: str = "prr_port",
    activity: str = "погрузочно-разгрузочная",
    refs: bool = True,
    rd_id: str = "1100000000",
    form: str = "card",
    extract_path: Path | None = None,
) -> Path:
    reference = (
        f'    registry_refs:\n      - {{license_type: rostrans.{license_type}, rd_id: "{rd_id}"}}\n'
        if refs
        else ""
    )
    path_line = f"\n        path: {extract_path}" if extract_path is not None else ""
    body = f"""version: 2
run:
  output_dir: {tmp_path}/out
  user_agent: "rbl-fetch/0.3 (+licensing@example.com)"
  rate_limit: {{min_interval_s: 2.0, jitter_s: 0.0}}
  retries: {{attempts: 1, backoff_s: 0.5}}
  timeouts: {{connect_s: 2, read_s: 10}}
egrul:
  base_url: "http://127.0.0.1:{port}"
  poll_interval_s: 0.5
  poll_timeout_s: 5
events:
  path: {tmp_path}/out/_events
companies:
  - id: company-a
    name: 'ПАО «Пример-Порт»'
    inn: "0000000000"
    ogrn: "0000000000000"
    license_types: [rostrans.{license_type}]
{reference}license_types:
  rostrans:
    title: "Ространснадзор"
    authority_any: ["Ространснадзор"]
    registry:
      adapter: rostrans_lookup
      extract:
        enabled: true
        form: {form}{path_line}
        refresh_h: 24
        max_age_h: 72
    types:
      {license_type}:
        title: "Тип Ространснадзора"
        activity_any: ["{activity}"]
"""
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture()
def egrul_server() -> Iterator[int]:
    stub = stub_module()
    server = stub.serve(0, "0000000000", PDF)
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture()
def card_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = CARD.read_bytes()

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    real = registry_extract.build_adapter

    def fake(
        cfg: RegistryCfg, *, user_agent: str = "", timeout_s: float = 30.0
    ) -> RegistryAdapter:
        if cfg.adapter == "rostrans_lookup":
            return RostransLookupAdapter(
                cfg.url or "https://rostransnadzor.gov.ru/card?rdId={rd_id}",
                cfg.dataset_id,
                status_map=cfg.status_map,
                user_agent=user_agent,
                timeout_s=timeout_s,
                transport=httpx.MockTransport(handler),
            )
        return real(cfg, user_agent=user_agent, timeout_s=timeout_s)

    monkeypatch.setattr(registry_extract, "build_adapter", fake)


def test_fetch_stores_one_egrul_and_one_registry_artifact(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    config = write_config(tmp_path, egrul_server)

    result = run_fetch(load_config(config))

    assert result.exit_code == 0
    event = result.event
    assert event["schema_version"] == 3
    entry = event["companies"][0]
    assert entry["status"] == "new"

    root = tmp_path / "out" / "company-a"
    egrul_files = sorted(path.name for path in root.glob("*.pdf"))
    assert len(egrul_files) == 1
    assert egrul_files[0].startswith("0000000000_EGRUL_")
    assert entry["extract"]["path"] == f"company-a/{egrul_files[0]}"
    pointer = json.loads((root / "current.json").read_text(encoding="utf-8"))
    assert pointer["kind"] == "egrul"
    assert not (root / "rostrans" / "prr_port").joinpath("archive").exists()

    year = datetime.now().year
    type_dir = root / "rostrans" / "prr_port" / str(year)
    assert (type_dir / f"0000000000_rostrans_prr_port_{date_of(entry)}.card.html").is_file()

    extract = entry["registry_extracts"][0]
    assert extract["license_type"] == "rostrans.prr_port"
    assert extract["document_form"] == "card"
    assert extract["status"] == "active"
    assert extract["status_caption"] == "Действует"
    assert extract["registry_version"] == "7.0"
    assert extract["change"] == "appeared"
    assert extract["stored"] is True
    assert extract["stale"] is False
    assert extract["path"].endswith(".card.json")
    assert extract["sha256"] == hashlib.sha256(
        (tmp_path / "out" / extract["path"]).read_bytes()
    ).hexdigest()
    assert entry["storage"] == [
        {
            "license_type": "rostrans.prr_port",
            "stored": True,
            "previous": None,
        }
    ]
    assert entry["errors"] == []

    card = json.loads((tmp_path / "out" / extract["path"]).read_text(encoding="utf-8"))
    assert card["schema_version"] == 1
    assert card["document_form"] == "card"
    assert card["license"]["erul"] == "Л000-00000-00/00000000"
    assert card["license"]["status"] == "active"
    assert card["company"]["inn"] == "0000000000"
    assert card["source"]["adapter"] == "rostrans_lookup"

    state = json.loads(
        (tmp_path / "out" / "_state" / "company-a.json").read_text(encoding="utf-8")
    )
    assert state["schema_version"] == 3
    assert state["registry_extracts"][0]["status"] == "active"
    assert state["registry_extracts"][0]["erul"] == "Л000-00000-00/00000000"
    assert state["registry_extracts"][0]["extract"]["path"] == extract["path"]
    assert list((tmp_path / "out" / "_events" / "fetch").rglob("*.json"))


def date_of(entry: dict[str, Any]) -> str:
    return str(entry["extract"]["date"])


def test_second_run_reuses_the_artifacts(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    config = write_config(tmp_path, egrul_server)
    first = run_fetch(load_config(config))
    assert first.exit_code == 0

    def artifacts() -> set[Path]:
        return {
            path
            for path in (tmp_path / "out").rglob("*")
            if path.is_file() and "_events" not in path.parts and "_state" not in path.parts
        }

    before = artifacts()
    second = run_fetch(load_config(config))

    assert second.exit_code == 0
    entry = second.event["companies"][0]
    assert entry["status"] == "no_changes"
    assert entry["extract"]["stored"] is False
    extract = entry["registry_extracts"][0]
    assert extract["change"] == "unchanged"
    assert extract["stored"] is False
    assert artifacts() == before


def test_no_extracts_skips_the_registry_part(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    config = write_config(tmp_path, egrul_server)

    result = run_fetch(load_config(config), skip_extracts=True)

    assert result.exit_code == 0
    entry = result.event["companies"][0]
    assert entry["registry_extracts"] == []
    assert entry["storage"] == []
    assert not (tmp_path / "out" / "company-a" / "rostrans").exists()


def test_foreign_card_is_not_written(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    config = write_config(
        tmp_path, egrul_server, license_type="auto", activity="перевозк"
    )

    result = run_fetch(load_config(config))

    assert result.exit_code == 4
    entry = result.event["companies"][0]
    assert entry["errors"][0]["code"] == "extract_mismatch"
    assert entry["registry_extracts"][0]["change"] == "unavailable"
    assert entry["registry_extracts"][0]["stored"] is False
    assert not (tmp_path / "out" / "company-a" / "rostrans").exists()


def test_missing_rd_id_is_reported_not_skipped(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    config = write_config(tmp_path, egrul_server, refs=False)

    result = run_fetch(load_config(config))

    assert result.exit_code == 4
    entry = result.event["companies"][0]
    assert entry["errors"][0]["code"] == "extract_unavailable"
    assert "rd_id_missing" in entry["errors"][0]["message"]
    assert entry["extract"]["stored"] is True  # the EGRUL part is intact
    assert entry["status"] == "new"


def test_factory_builds_the_lookup_adapter() -> None:
    from rbl_fetch.config.models import RegistryCfg

    adapter = build_adapter(
        RegistryCfg.model_validate(
            {
                "adapter": "rostrans_lookup",
                "dataset_id": "rostrans-lic",
                "extract": {"enabled": True, "form": "card"},
            }
        ),
        user_agent="rbl-fetch/0.3",
    )

    assert isinstance(adapter, RostransLookupAdapter)
    assert adapter.reconcile_supported is False


def test_pdf_form_stores_the_document_next_to_its_card(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    extracts = tmp_path / "extracts"
    extracts.mkdir()
    (extracts / "0000000000_rostrans_prr_port_2026-12-10.pdf").write_bytes(b"%PDF-1.7 scan")
    config = write_config(tmp_path, egrul_server, form="pdf", extract_path=extracts)

    result = run_fetch(load_config(config))

    assert result.exit_code == 0
    entry = result.event["companies"][0]
    extract = entry["registry_extracts"][0]
    assert extract["document_form"] == "pdf"
    assert extract["path"].endswith(".pdf")
    assert extract["change"] == "appeared"
    assert {warning["code"] for warning in entry["warnings"]} >= {"extract_unknown_status"}

    artifact = tmp_path / "out" / extract["path"]
    assert artifact.read_bytes() == b"%PDF-1.7 scan"
    card = json.loads(artifact.with_name(artifact.stem + ".card.json").read_text())
    assert card["document_form"] == "pdf"
    assert card["extract"]["path"] == extract["path"]
    assert card["license"]["status"] == "unknown"


def test_pdf_form_without_a_file_is_unavailable(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    extracts = tmp_path / "extracts"
    extracts.mkdir()
    config = write_config(tmp_path, egrul_server, form="pdf", extract_path=extracts)

    result = run_fetch(load_config(config))

    assert result.exit_code == 4
    entry = result.event["companies"][0]
    assert "file_missing" in entry["errors"][0]["message"]
    assert entry["registry_extracts"][0]["change"] == "unavailable"


def test_pdf_form_picks_the_newest_file_and_warns(
    tmp_path: Path, egrul_server: int, card_transport: None
) -> None:
    extracts = tmp_path / "extracts"
    extracts.mkdir()
    old = extracts / "0000000000_rostrans_prr_port_2026-12-01.pdf"
    old.write_bytes(b"%PDF-1.7 old")
    new = extracts / "0000000000_rostrans_prr_port_2026-12-10.pdf"
    new.write_bytes(b"%PDF-1.7 new")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    config = write_config(tmp_path, egrul_server, form="pdf", extract_path=extracts)

    result = run_fetch(load_config(config))

    assert result.exit_code == 0
    entry = result.event["companies"][0]
    assert {warning["code"] for warning in entry["warnings"]} >= {"extract_multiple_files"}
    assert entry["registry_extracts"][0]["path"].endswith("2026-12-10.pdf")
