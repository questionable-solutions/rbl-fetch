"""Configured client for atomic operations and their compositions."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from rbl_fetch.config import ConfigError, LoadedConfig, apply_filters, load_config
from rbl_fetch.config.models import (
    EgrulCfg,
    ReconcileCfg,
    RegistryExtractCfg,
    Retries,
    RunCfg,
    StorageCfg,
    Timeouts,
)
from rbl_fetch.events import EmitMode
from rbl_fetch.pipeline import FetchSettings, run_fetch
from rbl_fetch.reconcile import ReconcileSettings, run_reconcile
from rbl_fetch.results import OperationResult, RunStatus
from rbl_fetch.state import load_state, state_path


class RblClient:
    def __init__(self, loaded: LoadedConfig) -> None:
        self._loaded = loaded

    @classmethod
    def from_config(cls, path: str | Path) -> RblClient:
        return cls(load_config(path))

    def _scoped(
        self,
        *,
        companies: list[str] | None = None,
        departments: list[str] | None = None,
        license_types: list[str] | None = None,
    ) -> LoadedConfig:
        if not any((companies, departments, license_types)):
            return self._loaded
        loaded = self._loaded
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

    def _single(self, company_id: str, license_type: str | None = None) -> LoadedConfig:
        if license_type is not None and "." not in license_type:
            raise ConfigError([f"licence type must be 'department.type', got {license_type!r}"])
        loaded = self._scoped(
            companies=[company_id],
            license_types=[license_type] if license_type else None,
        )
        if len(loaded.config.companies) != 1:
            raise ConfigError(
                [f"company {company_id!r} is not subscribed to licence type {license_type!r}"]
            )
        return loaded

    @staticmethod
    def _status(exit_code: int) -> RunStatus:
        return {
            0: RunStatus.SUCCESS,
            4: RunStatus.PARTIAL,
            5: RunStatus.FAILED,
            6: RunStatus.MISMATCHES,
            75: RunStatus.RETRY_LATER,
        }.get(exit_code, RunStatus.FAILED)

    def _run_cfg(
        self,
        *,
        output_dir: Path | None = None,
        user_agent: str | None = None,
        retries: Retries | None = None,
        timeouts: Timeouts | None = None,
        retention_days: int | None = None,
        dry_run: bool | None = None,
        read_timeout_s: float | None = None,
    ) -> RunCfg:
        base = self._loaded.config.run
        effective_timeouts = timeouts or base.timeouts
        if read_timeout_s is not None:
            effective_timeouts = Timeouts(
                connect_s=effective_timeouts.connect_s,
                read_s=read_timeout_s,
            )
        values = base.model_dump()
        overrides = {
            "output_dir": output_dir,
            "user_agent": user_agent,
            "retries": retries,
            "timeouts": effective_timeouts,
            "retention_days": retention_days,
            "dry_run": dry_run,
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        return RunCfg.model_validate(values)

    def _egrul_cfg(
        self,
        *,
        base_url: str | None,
        poll_interval_s: float | None,
        poll_timeout_s: float | None,
    ) -> EgrulCfg:
        values = self._loaded.config.egrul.model_dump()
        overrides = {
            "base_url": base_url,
            "poll_interval_s": poll_interval_s,
            "poll_timeout_s": poll_timeout_s,
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        return EgrulCfg.model_validate(values)

    def _storage_cfg(
        self,
        *,
        storage: StorageCfg | None,
        egrul_layout: str | None,
        layout: str | None,
    ) -> StorageCfg:
        base = storage or self._loaded.config.storage
        values = base.model_dump()
        overrides = {"egrul_layout": egrul_layout, "layout": layout}
        values.update({key: value for key, value in overrides.items() if value is not None})
        return StorageCfg.model_validate(values)

    def _fetch_settings(
        self,
        *,
        output_dir: Path | None,
        events_dir: Path | None,
        emit_mode: EmitMode | None,
        dry_run: bool | None,
        storage: StorageCfg | None,
        retention_days: int | None,
        user_agent: str | None,
        retries: Retries | None,
        timeouts: Timeouts | None,
        base_url: str | None,
        poll_interval_s: float | None,
        poll_timeout_s: float | None,
        egrul_layout: str | None,
        layout: str | None,
        form: Literal["auto", "card", "pdf"] | None,
        extract_path: Path | None,
        read_timeout_s: float | None,
        extract: RegistryExtractCfg | None,
    ) -> FetchSettings:
        run = self._run_cfg(
            output_dir=output_dir,
            user_agent=user_agent,
            retries=retries,
            timeouts=timeouts,
            retention_days=retention_days,
            dry_run=dry_run,
            read_timeout_s=read_timeout_s,
        )
        extract_cfg = extract
        if extract is not None and (form is not None or extract_path is not None):
            values = extract.model_dump()
            overrides = {"form": form, "path": extract_path, "enabled": True}
            values.update({key: value for key, value in overrides.items() if value is not None})
            extract_cfg = RegistryExtractCfg.model_validate(values)
        return FetchSettings(
            output_dir=run.output_dir,
            events_dir=events_dir or self._loaded.config.events.path,
            emit_mode=emit_mode or run.emit,
            dry_run=run.dry_run,
            run=run,
            egrul=self._egrul_cfg(
                base_url=base_url,
                poll_interval_s=poll_interval_s,
                poll_timeout_s=poll_timeout_s,
            ),
            storage=self._storage_cfg(storage=storage, egrul_layout=egrul_layout, layout=layout),
            extract=extract_cfg,
        )

    def _fetch(
        self,
        loaded: LoadedConfig,
        *,
        operation: str,
        output_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        dry_run: bool | None = None,
        include_egrul: bool = True,
        include_extracts: bool = True,
        storage: StorageCfg | None = None,
        retention_days: int | None = None,
        user_agent: str | None = None,
        retries: Retries | None = None,
        timeouts: Timeouts | None = None,
        base_url: str | None = None,
        poll_interval_s: float | None = None,
        poll_timeout_s: float | None = None,
        egrul_layout: str | None = None,
        layout: str | None = None,
        rd_id: str | None = None,
        form: Literal["auto", "card", "pdf"] | None = None,
        extract_path: Path | None = None,
        read_timeout_s: float | None = None,
        extract: RegistryExtractCfg | None = None,
    ) -> OperationResult:
        settings = self._fetch_settings(
            output_dir=output_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            dry_run=dry_run,
            storage=storage,
            retention_days=retention_days,
            user_agent=user_agent,
            retries=retries,
            timeouts=timeouts,
            base_url=base_url,
            poll_interval_s=poll_interval_s,
            poll_timeout_s=poll_timeout_s,
            egrul_layout=egrul_layout,
            layout=layout,
            form=form,
            extract_path=extract_path,
            read_timeout_s=read_timeout_s,
            extract=extract,
        )
        result = run_fetch(
            loaded,
            settings,
            operation=operation,
            include_egrul=include_egrul,
            include_extracts=include_extracts,
            rd_id=rd_id,
        )
        return OperationResult(self._status(result.exit_code), result.event, result.artifacts)

    def fetch_all(
        self,
        *,
        output_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        dry_run: bool | None = None,
        include_extracts: bool = True,
        storage: StorageCfg | None = None,
        retention_days: int | None = None,
        user_agent: str | None = None,
        retries: Retries | None = None,
        timeouts: Timeouts | None = None,
        base_url: str | None = None,
        poll_interval_s: float | None = None,
        poll_timeout_s: float | None = None,
        egrul_layout: str | None = None,
        layout: str | None = None,
    ) -> OperationResult:
        return self._fetch(
            self._loaded,
            operation="fetch_all",
            output_dir=output_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            dry_run=dry_run,
            include_extracts=include_extracts,
            storage=storage,
            retention_days=retention_days,
            user_agent=user_agent,
            retries=retries,
            timeouts=timeouts,
            base_url=base_url,
            poll_interval_s=poll_interval_s,
            poll_timeout_s=poll_timeout_s,
            egrul_layout=egrul_layout,
            layout=layout,
        )

    def fetch_company(
        self,
        company_id: str,
        *,
        output_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        dry_run: bool | None = None,
        include_extracts: bool = True,
        storage: StorageCfg | None = None,
        retention_days: int | None = None,
        user_agent: str | None = None,
        retries: Retries | None = None,
        timeouts: Timeouts | None = None,
        base_url: str | None = None,
        poll_interval_s: float | None = None,
        poll_timeout_s: float | None = None,
        egrul_layout: str | None = None,
        layout: str | None = None,
    ) -> OperationResult:
        return self._fetch(
            self._scoped(companies=[company_id]),
            operation="fetch_company",
            output_dir=output_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            dry_run=dry_run,
            include_extracts=include_extracts,
            storage=storage,
            retention_days=retention_days,
            user_agent=user_agent,
            retries=retries,
            timeouts=timeouts,
            base_url=base_url,
            poll_interval_s=poll_interval_s,
            poll_timeout_s=poll_timeout_s,
            egrul_layout=egrul_layout,
            layout=layout,
        )

    def fetch_egrul(
        self,
        company_id: str,
        *,
        output_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        dry_run: bool | None = None,
        storage: StorageCfg | None = None,
        retention_days: int | None = None,
        user_agent: str | None = None,
        retries: Retries | None = None,
        timeouts: Timeouts | None = None,
        base_url: str | None = None,
        poll_interval_s: float | None = None,
        poll_timeout_s: float | None = None,
        egrul_layout: str | None = None,
    ) -> OperationResult:
        return self._fetch(
            self._single(company_id),
            operation="fetch_egrul",
            output_dir=output_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            dry_run=dry_run,
            include_extracts=False,
            storage=storage,
            retention_days=retention_days,
            user_agent=user_agent,
            retries=retries,
            timeouts=timeouts,
            base_url=base_url,
            poll_interval_s=poll_interval_s,
            poll_timeout_s=poll_timeout_s,
            egrul_layout=egrul_layout,
        )

    def fetch_registry_extract(
        self,
        company_id: str,
        license_type: str,
        *,
        rd_id: str | None = None,
        output_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        dry_run: bool | None = None,
        storage: StorageCfg | None = None,
        retention_days: int | None = None,
        user_agent: str | None = None,
        read_timeout_s: float | None = None,
        layout: str | None = None,
        form: Literal["auto", "card", "pdf"] | None = None,
        extract_path: Path | None = None,
    ) -> OperationResult:
        loaded = self._single(company_id, license_type)
        company = loaded.config.companies[0]
        department = loaded.config.license_types[license_type.split(".", 1)[0]]
        extract = department.registry.extract
        effective_form = form or extract.form
        refs = [ref.rd_id for ref in company.registry_refs if ref.license_type == license_type]
        if rd_id is None and effective_form != "pdf" and len(refs) > 1:
            raise ConfigError(
                [f"ambiguous_registry_ref: {license_type}; specify rd_id from {sorted(refs)}"]
            )
        selected_rd_id = rd_id or (refs[0] if len(refs) == 1 else None)
        return self._fetch(
            loaded,
            operation="fetch_registry_extract",
            output_dir=output_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            dry_run=dry_run,
            include_egrul=False,
            include_extracts=True,
            storage=storage,
            retention_days=retention_days,
            user_agent=user_agent,
            read_timeout_s=read_timeout_s,
            layout=layout,
            rd_id=selected_rd_id,
            form=form,
            extract_path=extract_path,
            extract=extract,
        )

    def _reconcile_settings(
        self,
        *,
        output_dir: Path | None,
        cache_dir: Path | None,
        report_dir: Path | None,
        events_dir: Path | None,
        emit_mode: EmitMode | None,
        offline: bool | None,
        refresh: bool | None,
        fail_on_mismatch: bool | None,
        lag_grace_days: int | None,
        download_timeout_s: float | None,
        snapshot_max_bytes: int | None,
    ) -> ReconcileSettings:
        base = self._loaded.config.reconcile
        run = self._run_cfg(output_dir=output_dir)
        values = base.model_dump()
        overrides = {
            "offline": offline,
            "fail_on_mismatch": fail_on_mismatch,
            "lag_grace_days": lag_grace_days,
            "download_timeout_s": download_timeout_s,
            "snapshot_max_bytes": snapshot_max_bytes,
        }
        values.update({key: value for key, value in overrides.items() if value is not None})
        reconcile = ReconcileCfg.model_validate(values)
        return ReconcileSettings(
            output_dir=run.output_dir,
            cache_dir=cache_dir or base.cache_dir or (run.output_dir / "_registries"),
            report_dir=report_dir or base.report_dir or (run.output_dir / "_reconcile"),
            events_dir=events_dir or self._loaded.config.events.path,
            emit_mode=emit_mode or base.emit,
            offline=reconcile.offline,
            refresh=bool(refresh),
            fail_on_mismatch=reconcile.fail_on_mismatch,
            run=run,
            reconcile=reconcile,
        )

    def _reconcile(
        self,
        loaded: LoadedConfig,
        *,
        operation: str,
        output_dir: Path | None = None,
        cache_dir: Path | None = None,
        report_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        offline: bool | None = None,
        refresh: bool | None = None,
        fail_on_mismatch: bool | None = None,
        lag_grace_days: int | None = None,
        download_timeout_s: float | None = None,
        snapshot_max_bytes: int | None = None,
        rd_id: str | None = None,
    ) -> OperationResult:
        settings = self._reconcile_settings(
            output_dir=output_dir,
            cache_dir=cache_dir,
            report_dir=report_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            offline=offline,
            refresh=refresh,
            fail_on_mismatch=fail_on_mismatch,
            lag_grace_days=lag_grace_days,
            download_timeout_s=download_timeout_s,
            snapshot_max_bytes=snapshot_max_bytes,
        )
        result = run_reconcile(
            loaded,
            settings,
            operation=operation,
            rd_id=rd_id,
        )
        return OperationResult(self._status(result.exit_code), result.event, result.artifacts)

    def reconcile_license(
        self,
        company_id: str,
        license_type: str,
        *,
        rd_id: str | None = None,
        output_dir: Path | None = None,
        cache_dir: Path | None = None,
        report_dir: Path | None = None,
        events_dir: Path | None = None,
        emit_mode: EmitMode | None = None,
        offline: bool | None = None,
        refresh: bool | None = None,
        fail_on_mismatch: bool | None = None,
        lag_grace_days: int | None = None,
        download_timeout_s: float | None = None,
        snapshot_max_bytes: int | None = None,
    ) -> OperationResult:
        loaded = self._single(company_id, license_type)
        settings = self._reconcile_settings(
            output_dir=output_dir,
            cache_dir=cache_dir,
            report_dir=report_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            offline=offline,
            refresh=refresh,
            fail_on_mismatch=fail_on_mismatch,
            lag_grace_days=lag_grace_days,
            download_timeout_s=download_timeout_s,
            snapshot_max_bytes=snapshot_max_bytes,
        )
        department_id = license_type.split(".", 1)[0]
        registry = loaded.config.license_types[department_id].registry
        if rd_id is None and registry.adapter in ("none", "rostrans_lookup"):
            state = load_state(state_path(settings.output_dir / "_state", company_id))
            cards = [
                item
                for item in (state.registry_extracts if state else [])
                if item.license_type == license_type
            ]
            if len(cards) > 1:
                refs = sorted(item.rd_id for item in cards)
                raise ConfigError(
                    [f"ambiguous_registry_ref: {license_type}; specify rd_id from {refs}"]
                )
            rd_id = cards[0].rd_id if cards else None
        result = run_reconcile(loaded, settings, operation="reconcile_license", rd_id=rd_id)
        return OperationResult(self._status(result.exit_code), result.event, result.artifacts)

    def reconcile_company(
        self,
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
        lag_grace_days: int | None = None,
        download_timeout_s: float | None = None,
        snapshot_max_bytes: int | None = None,
    ) -> OperationResult:
        loaded = (
            self._single(company_id, license_type) if license_type else self._single(company_id)
        )
        return self._reconcile(
            loaded,
            operation="reconcile_company",
            output_dir=output_dir,
            cache_dir=cache_dir,
            report_dir=report_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            offline=offline,
            refresh=refresh,
            fail_on_mismatch=fail_on_mismatch,
            lag_grace_days=lag_grace_days,
            download_timeout_s=download_timeout_s,
            snapshot_max_bytes=snapshot_max_bytes,
        )

    def reconcile_type(
        self,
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
        lag_grace_days: int | None = None,
        download_timeout_s: float | None = None,
        snapshot_max_bytes: int | None = None,
    ) -> OperationResult:
        return self._reconcile(
            self._scoped(companies=companies, license_types=[license_type]),
            operation="reconcile_type",
            output_dir=output_dir,
            cache_dir=cache_dir,
            report_dir=report_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            offline=offline,
            refresh=refresh,
            fail_on_mismatch=fail_on_mismatch,
            lag_grace_days=lag_grace_days,
            download_timeout_s=download_timeout_s,
            snapshot_max_bytes=snapshot_max_bytes,
        )

    def reconcile_department(
        self,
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
        lag_grace_days: int | None = None,
        download_timeout_s: float | None = None,
        snapshot_max_bytes: int | None = None,
    ) -> OperationResult:
        return self._reconcile(
            self._scoped(departments=[department_id]),
            operation="reconcile_department",
            output_dir=output_dir,
            cache_dir=cache_dir,
            report_dir=report_dir,
            events_dir=events_dir,
            emit_mode=emit_mode,
            offline=offline,
            refresh=refresh,
            fail_on_mismatch=fail_on_mismatch,
            lag_grace_days=lag_grace_days,
            download_timeout_s=download_timeout_s,
            snapshot_max_bytes=snapshot_max_bytes,
        )
