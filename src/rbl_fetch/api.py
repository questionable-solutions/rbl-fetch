"""Public Python entry points for fetching extracts and reconciling licences."""

from __future__ import annotations

from pathlib import Path

from rbl_fetch.config import LoadedConfig, apply_filters, load_config
from rbl_fetch.events import EmitMode
from rbl_fetch.pipeline import RunResult, run_fetch
from rbl_fetch.reconcile import ReconcileResult, run_reconcile


def scoped_config(
    config_path: str | Path,
    *,
    companies: list[str] | None = None,
    departments: list[str] | None = None,
    license_types: list[str] | None = None,
) -> LoadedConfig:
    """Load a YAML configuration and optionally narrow its execution scope."""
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


def fetch(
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
) -> RunResult:
    """Fetch EGRUL extracts and return the run event, exit code and artifact paths.

    ``exit_code`` follows the CLI contract: 0 is success, 4 is partial success,
    5 is failure and 75 asks the orchestrator to retry after a captcha.
    """
    return run_fetch(
        scoped_config(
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


def reconcile(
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
) -> ReconcileResult:
    """Reconcile selected licences and return the event, exit code and reports.

    Exit codes 4 and 6 describe completed runs with partial data or mismatches.
    Code 5 denotes failure; configuration errors raise ``ConfigError``.
    """
    return run_reconcile(
        scoped_config(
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
