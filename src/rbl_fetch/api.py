"""Compatibility functions; prefer one RblClient for a series of operations."""

from __future__ import annotations

from pathlib import Path

from rbl_fetch.client import RblClient
from rbl_fetch.events import EmitMode
from rbl_fetch.results import OperationResult


def fetch_all(
    config_path: str | Path,
    *,
    output_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    dry_run: bool | None = None,
    include_extracts: bool = True,
) -> OperationResult:
    return RblClient.from_config(config_path).fetch_all(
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
    return RblClient.from_config(config_path).fetch_company(
        company_id,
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
    output_dir: Path | None = None,
    cache_dir: Path | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool | None = None,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    return RblClient.from_config(config_path).reconcile_department(
        department_id,
        output_dir=output_dir,
        cache_dir=cache_dir,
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
    output_dir: Path | None = None,
    cache_dir: Path | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool | None = None,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    return RblClient.from_config(config_path).reconcile_type(
        license_type,
        companies=companies,
        output_dir=output_dir,
        cache_dir=cache_dir,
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
    output_dir: Path | None = None,
    cache_dir: Path | None = None,
    report_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    offline: bool | None = None,
    refresh: bool | None = None,
    fail_on_mismatch: bool | None = None,
) -> OperationResult:
    return RblClient.from_config(config_path).reconcile_company(
        company_id,
        license_type=license_type,
        output_dir=output_dir,
        cache_dir=cache_dir,
        report_dir=report_dir,
        events_dir=events_dir,
        emit_mode=emit_mode,
        offline=offline,
        refresh=refresh,
        fail_on_mismatch=fail_on_mismatch,
    )
