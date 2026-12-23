"""Department plans are deterministic and independent of Airflow."""

from __future__ import annotations

from pathlib import Path

import pytest

from rbl_fetch.config import ConfigError
from rbl_fetch.planning import department_plan

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_layouts_produce_the_same_department_plan() -> None:
    single = department_plan(CONFIG_DIR / "example.yaml", "fstec")
    split = department_plan(CONFIG_DIR / "split", "fstec")

    assert single == split
    assert [(item.type_id, item.companies) for item in single.license_types] == [
        ("szki", ("company-a",)),
        ("tzki", ("company-a",)),
    ]


def test_department_plan_includes_all_types_and_only_subscribed_companies() -> None:
    plan = department_plan(CONFIG_DIR / "example.yaml", "rostrans")

    assert [(item.license_type, item.companies) for item in plan.license_types] == [
        ("rostrans.auto", ("company-a", "company-b")),
        ("rostrans.prr_port", ("company-a",)),
    ]


def test_unknown_department_is_a_config_error() -> None:
    with pytest.raises(ConfigError, match="unknown department"):
        department_plan(CONFIG_DIR / "example.yaml", "unknown")
