"""Fetch EGRUL extracts and reconcile licences from Python or the CLI."""

from rbl_fetch._version import __version__
from rbl_fetch.api import (
    fetch_all,
    fetch_company,
    reconcile_company,
    reconcile_department,
    reconcile_type,
)
from rbl_fetch.client import RblClient
from rbl_fetch.planning import DepartmentPlan, LicenseTypePlan, department_plan
from rbl_fetch.results import (
    OperationError,
    OperationResult,
    RetryLaterError,
    RunFailedError,
    RunStatus,
)

__all__ = [
    "DepartmentPlan",
    "LicenseTypePlan",
    "OperationError",
    "OperationResult",
    "RetryLaterError",
    "RblClient",
    "RunFailedError",
    "RunStatus",
    "__version__",
    "department_plan",
    "fetch_all",
    "fetch_company",
    "reconcile_company",
    "reconcile_department",
    "reconcile_type",
]
