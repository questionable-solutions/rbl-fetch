"""Airflow-independent descriptions of department work."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rbl_fetch.config import ConfigError, load_config
from rbl_fetch.config.models import company_type_refs


@dataclass(frozen=True)
class LicenseTypePlan:
    """Companies subscribed to one licence type."""

    department: str
    type_id: str
    license_type: str
    title: str
    companies: tuple[str, ...]


@dataclass(frozen=True)
class DepartmentPlan:
    """Stable building blocks for a manually written or generated DAG."""

    department: str
    title: str
    license_types: tuple[LicenseTypePlan, ...]


def department_plan(config_path: str | Path, department_id: str) -> DepartmentPlan:
    """Return all types of a department and their enabled companies."""
    config = load_config(config_path).config
    department = config.license_types.get(department_id)
    if department is None:
        raise ConfigError(
            [f"unknown department: {department_id!r}; known: {sorted(config.license_types)}"]
        )
    types: list[LicenseTypePlan] = []
    for type_id in sorted(department.types):
        license_type = f"{department_id}.{type_id}"
        companies = tuple(
            company.id
            for company in sorted(config.companies, key=lambda item: item.id)
            if company.enabled
            and license_type in company_type_refs(company, config.license_types)
        )
        types.append(
            LicenseTypePlan(
                department=department_id,
                type_id=type_id,
                license_type=license_type,
                title=department.types[type_id].title,
                companies=companies,
            )
        )
    return DepartmentPlan(
        department=department_id,
        title=department.title,
        license_types=tuple(types),
    )
