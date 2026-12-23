from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import rbl_fetch.api as api
from rbl_fetch import (
    RunStatus,
    fetch_all,
    fetch_company,
    reconcile_company,
    reconcile_department,
    reconcile_type,
)
from rbl_fetch.config import LoadedConfig
from rbl_fetch.pipeline import RunResult
from rbl_fetch.reconcile import ReconcileResult
from rbl_fetch.results import RetryLaterError, RunFailedError

CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"


def capture_fetch(monkeypatch: pytest.MonkeyPatch, exit_code: int = 0) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake(loaded: LoadedConfig, **kwargs: Any) -> RunResult:
        captured["loaded"] = loaded
        captured.update(kwargs)
        return RunResult({"run_id": "fetch-1", "totals": {"companies": 1}}, exit_code, ["event"])

    monkeypatch.setattr(api, "run_fetch", fake)
    return captured


def capture_reconcile(monkeypatch: pytest.MonkeyPatch, exit_code: int = 0) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    def fake(loaded: LoadedConfig, **kwargs: Any) -> ReconcileResult:
        captured["loaded"] = loaded
        captured.update(kwargs)
        return ReconcileResult(
            {"run_id": "reconcile-1", "totals": {"companies": 1}}, exit_code, ["report"]
        )

    monkeypatch.setattr(api, "run_reconcile", fake)
    return captured


def test_fetch_all_uses_the_full_config(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)

    result = fetch_all(CONFIG, include_extracts=False)

    assert len(captured["loaded"].config.companies) == 2
    assert captured["include_extracts"] is False
    assert result.status is RunStatus.SUCCESS
    assert result.summary == {
        "run_id": "fetch-1",
        "status": "success",
        "totals": {"companies": 1},
        "artifacts": ["event"],
    }
    assert not hasattr(result, "exit_code")


def test_fetch_company_limits_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = capture_fetch(monkeypatch)

    fetch_company(CONFIG, "company-a")

    assert [item.id for item in captured["loaded"].config.companies] == ["company-a"]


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
