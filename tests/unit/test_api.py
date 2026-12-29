from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import rbl_fetch.client as client_module
from rbl_fetch import (
    RblClient,
    RunStatus,
    fetch_all,
    fetch_company,
    reconcile_company,
    reconcile_department,
    reconcile_type,
)
from rbl_fetch.config import ConfigError, LoadedConfig
from rbl_fetch.config.models import S3Cfg, StorageCfg
from rbl_fetch.pipeline import FetchSettings, RunResult
from rbl_fetch.reconcile import ReconcileResult, ReconcileSettings
from rbl_fetch.results import RetryLaterError, RunFailedError

CONFIG = Path(__file__).resolve().parents[2] / "examples" / "config" / "single.yaml"


def capture_fetch(monkeypatch: pytest.MonkeyPatch, exit_code: int = 0) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake(loaded: LoadedConfig, settings: FetchSettings, **kwargs: Any) -> RunResult:
        captured["loaded"] = loaded
        captured["settings"] = settings
        captured.update(kwargs)
        operation = str(kwargs["operation"])
        return RunResult(
            {"run_id": "fetch-1", "operation": operation, "totals": {"companies": 1}},
            exit_code,
            ["event"],
        )

    monkeypatch.setattr(client_module, "run_fetch", fake)
    return captured


def capture_reconcile(monkeypatch: pytest.MonkeyPatch, exit_code: int = 0) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake(loaded: LoadedConfig, settings: ReconcileSettings, **kwargs: Any) -> ReconcileResult:
        captured["loaded"] = loaded
        captured["settings"] = settings
        captured.update(kwargs)
        return ReconcileResult(
            {
                "run_id": "reconcile-1",
                "operation": str(kwargs["operation"]),
                "totals": {"companies": 1},
            },
            exit_code,
            ["report"],
        )

    monkeypatch.setattr(client_module, "run_reconcile", fake)
    return captured


def test_fetch_all_uses_the_full_config(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)

    result = fetch_all(CONFIG, include_extracts=False)

    assert len(captured["loaded"].config.companies) == 2
    assert captured["include_extracts"] is False
    assert result.status is RunStatus.SUCCESS
    assert result.summary == {
        "run_id": "fetch-1",
        "operation": "fetch_all",
        "status": "success",
        "totals": {"companies": 1},
        "artifacts": ["event"],
    }
    assert not hasattr(result, "exit_code")


def test_fetch_company_limits_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)

    fetch_company(CONFIG, "company-a")

    assert [item.id for item in captured["loaded"].config.companies] == ["company-a"]


def test_client_reuses_loaded_config(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)
    client = RblClient.from_config(CONFIG)

    client.fetch_company("company-a")
    client.fetch_all()

    assert len(captured["loaded"].config.companies) == 2
    assert captured["operation"] == "fetch_all"


def test_reconcile_department_limits_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_reconcile(monkeypatch)

    reconcile_department(CONFIG, "fstec")

    assert list(captured["loaded"].config.license_types) == ["fstec"]
    assert [item.id for item in captured["loaded"].config.companies] == ["company-a"]


def test_reconcile_type_accepts_optional_company_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = capture_reconcile(monkeypatch)

    reconcile_type(CONFIG, "rostrans.prr_port", companies=["company-a"])

    company = captured["loaded"].config.companies[0]
    assert company.license_types == ["rostrans.prr_port"]


def test_reconcile_company_optionally_limits_type(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_reconcile(monkeypatch)

    reconcile_company(CONFIG, "company-a", license_type="fstec.tzki")

    company = captured["loaded"].config.companies[0]
    assert company.license_types == ["fstec.tzki"]


def test_operation_overrides_are_resolved_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)
    client = RblClient.from_config(CONFIG)
    output_root = Path("/tmp/one-off")

    client.fetch_egrul(
        "company-a",
        output_root=output_root,
        egrul_layout="custom/{company_name}",
        dry_run=True,
    )
    first = captured["settings"]
    assert first.storage.output_root == output_root
    assert first.storage.egrul_layout == "custom/{company_name}"
    assert first.dry_run is True

    client.fetch_all()

    second = captured["settings"]
    assert second.storage.output_root == Path("/data")
    assert second.storage.egrul_layout == "{company_name}"
    assert second.dry_run is False

    storage = StorageCfg(
        kind="s3",
        s3=S3Cfg(
            bucket="one-off-documents",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
        ),
    )
    client.fetch_egrul("company-a", storage=storage)
    assert captured["settings"].storage == storage
    with pytest.raises(ConfigError, match="only valid for filesystem"):
        client.fetch_egrul("company-a", storage=storage, output_root=output_root)


def test_reconcile_overrides_control_storage_and_behaviour(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    captured = capture_reconcile(monkeypatch)
    client = RblClient.from_config(CONFIG)
    output_root = tmp_path / "state"

    client.reconcile_license(
        "company-a",
        "rostrans.prr_port",
        output_root=output_root,
        offline=False,
        refresh=True,
        fail_on_mismatch=True,
        lag_grace_days=20,
        download_timeout_s=30,
        snapshot_max_bytes=2_000_000,
    )

    settings = captured["settings"]
    assert settings.storage.output_root == output_root
    assert settings.offline is False
    assert settings.refresh is True
    assert settings.fail_on_mismatch is True
    assert settings.reconcile.lag_grace_days == 20
    assert settings.reconcile.download_timeout_s == 30
    assert settings.reconcile.snapshot_max_bytes == 2_000_000


@pytest.mark.parametrize(
    ("exit_code", "status"),
    [
        (0, RunStatus.SUCCESS),
        (4, RunStatus.PARTIAL),
        (6, RunStatus.MISMATCHES),
        (5, RunStatus.FAILED),
        (75, RunStatus.RETRY_LATER),
    ],
)
def test_internal_exit_codes_become_semantic_statuses(
    monkeypatch: pytest.MonkeyPatch, exit_code: int, status: RunStatus
) -> None:
    capture_fetch(monkeypatch, exit_code)

    assert fetch_all(CONFIG).status is status


def test_raise_for_failure_exposes_result(monkeypatch: pytest.MonkeyPatch) -> None:
    capture_fetch(monkeypatch, 5)
    failed = fetch_all(CONFIG)
    with pytest.raises(RunFailedError) as error:
        failed.raise_for_failure()
    assert error.value.result is failed

    capture_fetch(monkeypatch, 75)
    with pytest.raises(RetryLaterError):
        fetch_all(CONFIG).raise_for_failure()
