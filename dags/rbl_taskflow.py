"""TaskFlow entry points: a shared EGRUL DAG and a department DAG factory."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

try:
    from airflow.sdk import dag, task, task_group
except ImportError:
    from airflow.decorators import dag, task, task_group

from airflow.models.dag import DAG

from rbl_fetch import LicenseTypePlan, department_plan, fetch, reconcile

DEFAULT_CONFIG = os.environ.get("RBL_FETCH_CONFIG", "config/local.yaml")


def _summary(result: Any) -> dict[str, Any]:
    if result.exit_code in {2, 5, 75}:
        raise RuntimeError(f"rbl-fetch finished with exit code {result.exit_code}")
    return {
        "run_id": result.event["run_id"],
        "exit_code": result.exit_code,
        "totals": result.event.get("totals", {}),
        "artifacts": result.artifacts,
    }


@task(execution_timeout=timedelta(minutes=30), retries=2, retry_delay=timedelta(minutes=45))
def fetch_all(config_path: str) -> dict[str, Any]:
    """Fetch all enabled companies sequentially in one EGRUL run."""
    return _summary(fetch(config_path))


@task
def reconcile_company(
    config_path: str,
    department: str,
    license_type: str,
    company: str,
) -> dict[str, Any]:
    """Reconcile one company and licence type."""
    return _summary(
        reconcile(
            config_path,
            companies=[company],
            departments=[department],
            license_types=[license_type],
        )
    )


@dag(
    dag_id="rbl_fetch",
    schedule="0 2 * * *",
    start_date=datetime(2026, 1, 1),
    catchup=False,
    max_active_tasks=1,
    tags=["rbl", "egrul"],
)
def shared_fetch_dag() -> None:
    fetch_all(DEFAULT_CONFIG)


fetch_dag = shared_fetch_dag()


def build_department_dag(
    config_path: str | Path,
    department_id: str,
    *,
    dag_id: str | None = None,
    schedule: str | None = "0 4 * * *",
    start_date: datetime = datetime(2026, 1, 1),
    retries: int = 1,
    retry_delay: timedelta = timedelta(minutes=20),
    execution_timeout: timedelta = timedelta(minutes=45),
    tags: list[str] | None = None,
) -> DAG:
    """Build one reconciliation DAG with a task group per licence type."""
    config_path = str(config_path)
    plan = department_plan(config_path, department_id)

    @dag(
        dag_id=dag_id or f"rbl_reconcile_{department_id}",
        schedule=schedule,
        start_date=start_date,
        catchup=False,
        max_active_tasks=1,
        tags=tags or ["rbl", "reconcile", department_id],
    )
    def department_dag() -> None:
        def add_type_group(type_plan: LicenseTypePlan) -> None:
            @task_group(group_id=type_plan.type_id)
            def reconcile_type() -> None:
                for company in type_plan.companies:
                    reconcile_company.override(
                        task_id=company,
                        retries=retries,
                        retry_delay=retry_delay,
                        execution_timeout=execution_timeout,
                    )(config_path, department_id, type_plan.license_type, company)

            reconcile_type()

        for type_plan in plan.license_types:
            add_type_group(type_plan)

    return department_dag()
