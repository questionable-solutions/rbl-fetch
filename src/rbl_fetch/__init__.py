"""Fetch EGRUL extracts and reconcile licences from Python or the CLI."""

from rbl_fetch._version import __version__
from rbl_fetch.api import fetch, reconcile
from rbl_fetch.pipeline import RunResult
from rbl_fetch.planning import DepartmentPlan, LicenseTypePlan, department_plan
from rbl_fetch.reconcile import ReconcileResult

__all__ = [
    "DepartmentPlan",
    "LicenseTypePlan",
    "ReconcileResult",
    "RunResult",
    "__version__",
    "department_plan",
    "fetch",
    "reconcile",
]
