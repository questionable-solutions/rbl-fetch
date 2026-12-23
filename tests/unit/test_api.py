"""Public API delegates CLI-independent scoped runs."""

from __future__ import annotations

from pathlib import Path

from rbl_fetch.api import scoped_config
from rbl_fetch.pipeline import RunResult

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_scoped_config_selects_company_and_type() -> None:
    loaded = scoped_config(
        CONFIG_DIR / "example.yaml",
        companies=["company-a"],
        departments=["fstec"],
        license_types=["fstec.tzki"],
    )

    assert [company.id for company in loaded.config.companies] == ["company-a"]
    assert loaded.config.companies[0].license_types == ["fstec.tzki"]
    assert list(loaded.config.license_types) == ["fstec"]
    assert list(loaded.config.license_types["fstec"].types) == ["tzki"]


def test_unscoped_config_keeps_original_object() -> None:
    first = scoped_config(CONFIG_DIR / "split")
    second = scoped_config(CONFIG_DIR / "split")

    assert first.config == second.config
    assert first.sha256 == second.sha256


def test_run_result_is_available_to_library_users() -> None:
    result = RunResult(event={"mode": "fetch"}, exit_code=0)

    assert result.event["mode"] == "fetch"
    assert result.artifacts == []
