"""Public operations with explicit company, department and licence-type scopes."""

from __future__ import annotations

from pathlib import Path

from rbl_fetch.config import LoadedConfig, apply_filters, load_config
from rbl_fetch.events import EmitMode
from rbl_fetch.pipeline import run_fetch
from rbl_fetch.reconcile import run_reconcile
from rbl_fetch.results import OperationResult, RunStatus


def _scoped_config(
    config_path: str | Path,
    *,
    companies: list[str] | None = None,
    departments: list[str] | None = None,
    license_types: list[str] | None = None,
) -> LoadedConfig:
    loaded = load_config(config_path)
    if not any((companies, departments, license_types)):
        return loaded
    return LoadedConfig(
        config=apply_filters(
            loaded.config,
            companies=companies,
            departments=departments,
            license_types=license_types,
        ),
        files=loaded.files,
        sha256=loaded.sha256,
        root=loaded.root,
        layout=loaded.layout,
    )


def _status(exit_code: int) -> RunStatus:
    return {
        0: RunStatus.SUCCESS,
        4: RunStatus.PARTIAL,
        5: RunStatus.FAILED,
        6: RunStatus.MISMATCHES,
        75: RunStatus.RETRY_LATER,
    }.get(exit_code, RunStatus.FAILED)


def _fetch_scope(
    config_path: str | Path,
    *,
    companies: list[str] | None = None,
    departments: list[str] | None = None,
    license_types: list[str] | None = None,
    output_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    dry_run: bool | None = None,
    include_extracts: bool = True,
) -> OperationResult:
    result = run_fetch(
        _scoped_config(
            config_path,
            companies=companies,
            departments=departments,
            license_types=license_types,
        ),
        output_dir=output_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        dry_run=dry_run,
        include_extracts=include_extracts,
    )
    return OperationResult(_status(result.exit_code), result.event, result.artifacts)


def _reconcile_scope(
    config_path: str | Path,
    *,
    companies: list[str] | None = None,
    departments: list[str] | None = None,
    license_types: list[str] | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool = False,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    result = run_reconcile(
        _scoped_config(
            config_path,
            companies=companies,
            departments=departments,
            license_types=license_types,
        ),
        report_dir=report_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        offline=offline,
        refresh=refresh,
        fail_on_mismatch=fail_on_mismatch,
    )
    return OperationResult(_status(result.exit_code), result.event, result.artifacts)


def fetch_all(
    config_path: str | Path,
    *,
    output_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    dry_run: bool | None = None,
    include_extracts: bool = True,
) -> OperationResult:
    """Fetch every enabled company in one sequential run."""
    return _fetch_scope(
        config_path,
        output_dir=output_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        dry_run=dry_run,
        include_extracts=include_extracts,
    )


def fetch_company(
    config_path: str | Path,
    company_id: str,
    *,
    output_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    dry_run: bool | None = None,
    include_extracts: bool = True,
) -> OperationResult:
    """Fetch one company and its configured registry documents."""
    return _fetch_scope(
        config_path,
        companies=[company_id],
        output_dir=output_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        dry_run=dry_run,
        include_extracts=include_extracts,
    )


def reconcile_department(
    config_path: str | Path,
    department_id: str,
    *,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool = False,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    """Reconcile all enabled companies subscribed to one department."""
    return _reconcile_scope(
        config_path,
        departments=[department_id],
        report_dir=report_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        offline=offline,
        refresh=refresh,
        fail_on_mismatch=fail_on_mismatch,
    )


def reconcile_type(
    config_path: str | Path,
    license_type: str,
    *,
    companies: list[str] | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool = False,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    """Reconcile one fully qualified licence type across selected companies."""
    return _reconcile_scope(
        config_path,
        companies=companies,
        license_types=[license_type],
        report_dir=report_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        offline=offline,
        refresh=refresh,
        fail_on_mismatch=fail_on_mismatch,
    )


def reconcile_company(
    config_path: str | Path,
    company_id: str,
    *,
    license_type: str | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool = False,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    """Reconcile one company, optionally restricted to one licence type."""
    return _reconcile_scope(
        config_path,
        companies=[company_id],
        license_types=[license_type] if license_type else None,
        report_dir=report_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        offline=offline,
        refresh=refresh,
        fail_on_mismatch=fail_on_mismatch,
    )
