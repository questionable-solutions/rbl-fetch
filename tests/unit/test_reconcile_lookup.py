"""`reconcile` with a lookup-only adapter: not_checked, never a fake verdict (spec.md §8.2)."""

from __future__ import annotations

from pathlib import Path

from rbl_fetch.config import load_config
from rbl_fetch.reconcile import run_reconcile

CONFIG = """version: 2
run:
  output_dir: {out}
  user_agent: "rbl-fetch/0.3 (+licensing@example.com)"
events:
  path: {out}/_events
reconcile:
  offline: true
companies:
  - id: company-a
    name: 'ПАО «Пример-Порт»'
    inn: "0000000000"
    license_types: [rostrans.prr_port]
license_types:
  rostrans:
    title: "Ространснадзор"
    authority_any: ["Ространснадзор"]
    registry:
      adapter: rostrans_lookup
      dataset_id: "rostrans-lic"
      extract: {{enabled: true, form: card}}
    types:
      prr_port:
        title: "ПРР"
        activity_any: ["погрузочно-разгрузочная"]
"""


def test_lookup_adapter_is_not_checked_without_an_error_code(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG.format(out=tmp_path / "out"), encoding="utf-8")

    result = run_reconcile(load_config(path))

    assert result.exit_code == 6  # неполнота покрытия — результат, а не сбой
    event = result.event
    registry = event["registries"][0]
    assert registry["department"] == "rostrans"
    assert registry["adapter"] == "rostrans_lookup"
    assert registry["dataset_id"] == "rostrans-lic"
    assert registry["status"] == "ok"
    assert registry["errors"][0]["code"] == "reconcile_not_supported"
    assert registry["records"] == 0
    assert {warning["code"] for warning in event["warnings"]} >= {"reconcile_not_supported"}

    entry = event["companies"][0]
    assert entry["status"] == "partial"
    assert entry["licenses"][0]["verdict"] == "not_checked"
    assert "сверка не выполняется" in entry["licenses"][0]["notes"]
    assert entry["licenses"][0]["registry"] is None
    assert not (tmp_path / "out" / "_state").exists()
