"""Compare departmental registries with saved EGRUL state."""

from __future__ import annotations

import csv
import io
import json
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import structlog

from rbl_fetch import __version__
from rbl_fetch.config.loader import LoadedConfig
from rbl_fetch.config.models import Company, QualifiedType, ReconcileCfg, RunCfg, resolve_types
from rbl_fetch.events import EmitMode, emit, envelope
from rbl_fetch.matching import match_types, numbers_relation
from rbl_fetch.registries import AdapterNotImplemented, build_adapter
from rbl_fetch.registries.base import (
    PreparedSource,
    RegistryAdapter,
    RegistryContext,
    RegistryRecord,
    RegistrySchemaMismatch,
    RegistrySource,
    RegistryUnavailable,
    Status,
)
from rbl_fetch.state import (
    CompanyState,
    StoredLicence,
    StoredRegistryExtract,
    load_state,
    state_path,
    timestamp,
)

log = structlog.get_logger()

MISMATCH_VERDICTS = {"registry_only", "egrul_only", "number_mismatch", "terminated_in_registry"}
VERDICTS = (
    "match",
    "egrul_lagging",
    "registry_only",
    "egrul_only",
    "number_mismatch",
    "terminated_in_registry",
    "no_egrul_state",
    "not_checked",
)


@dataclass
class ReconcileResult:
    event: dict[str, Any]
    exit_code: int
    artifacts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReconcileSettings:
    output_dir: Path
    cache_dir: Path
    report_dir: Path
    events_dir: Path
    emit_mode: EmitMode
    offline: bool
    refresh: bool
    fail_on_mismatch: bool
    run: RunCfg
    reconcile: ReconcileCfg


@dataclass
class PreparedRegistry:
    department_id: str
    adapter: RegistryAdapter | None
    prepared: PreparedSource | None
    error: str | None = None
    error_code: str | None = None


def _run_id() -> str:
    return f"{datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def _days_since(value: str | None) -> int | None:
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return (date.today() - parsed).days


def _verdict(
    records: list[RegistryRecord],
    egrul: StoredLicence | None,
    *,
    grace_days: int,
) -> tuple[str, str | None, str | None]:
    present = egrul is not None and egrul.status == "active"
    active = [record for record in records if record.status == "active"]
    inactive = [record for record in records if record.status in ("suspended", "terminated")]
    if not records:
        return ("egrul_only" if present else "match"), None, None
    if not active:
        if present:
            relation = numbers_relation(inactive[0].number, egrul.number if egrul else None)
            return (
                "terminated_in_registry",
                relation,
                "в реестре лицензия прекращена/приостановлена",
            )
        return "match", None, None
    best = active[0]
    if present and egrul is not None:
        relation = numbers_relation(best.number, egrul.number)
        if relation == "equal":
            return "match", relation, None
        return "number_mismatch", relation, None
    age = _days_since(best.issued_at)
    if age is not None and age <= grace_days:
        return "egrul_lagging", None, f"выдана {best.issued_at}, окно {grace_days} дн."
    return "registry_only", None, None


def _registry_entry(
    department_id: str,
    prepared: PreparedRegistry,
    adapter_cfg_adapter: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "department": department_id,
        "adapter": adapter_cfg_adapter,
        "dataset_id": None,
        "source": None,
        "status": "unavailable",
        "snapshot": None,
        "records": 0,
        "errors": [],
    }
    if prepared.error is not None:
        payload["errors"].append(
            {"code": prepared.error_code or "unavailable", "message": prepared.error}
        )
        return payload
    assert prepared.prepared is not None
    source = prepared.prepared.source
    payload.update(
        {
            "dataset_id": source.dataset_id,
            "source": source.url,
            "status": "stale" if prepared.prepared.stale else "ok",
            "snapshot": {
                "path": prepared.prepared.path,
                "sha256": source.sha256,
                "bytes": source.bytes,
                "fetched_at": source.fetched_at,
                "published_at": source.published_at,
            },
            "records": prepared.prepared.records_indexed,
        }
    )
    return payload


def _prepare_registries(
    config: LoadedConfig,
    departments: list[str],
    inn_scope: frozenset[str],
    settings: ReconcileSettings,
) -> tuple[dict[str, PreparedRegistry], list[dict[str, Any]]]:
    cfg = config.config
    cache_dir = settings.cache_dir
    prepared: dict[str, PreparedRegistry] = {}
    entries: list[dict[str, Any]] = []
    for department_id in departments:
        department = cfg.license_types[department_id]
        registry = department.registry
        if registry.adapter in ("none", "rostrans_lookup"):
            continue
        ctx = RegistryContext(
            inn_scope=inn_scope,
            cache_dir=cache_dir,
            offline=settings.offline,
            refresh=settings.refresh,
            max_bytes=registry.max_bytes or settings.reconcile.snapshot_max_bytes,
            timeout_s=settings.reconcile.download_timeout_s,
            user_agent=settings.run.user_agent,
            refresh_h=registry.refresh_h,
            max_age_h=registry.max_age_h,
        )
        try:
            adapter = build_adapter(registry)
            source = adapter.prepare(ctx)
        except AdapterNotImplemented:
            prepared[department_id] = PreparedRegistry(
                department_id,
                None,
                None,
                f"adapter {registry.adapter!r} is not implemented yet",
                "adapter_not_implemented",
            )
        except RegistrySchemaMismatch as exc:
            prepared[department_id] = PreparedRegistry(
                department_id, None, None, str(exc), "registry_schema_mismatch"
            )
        except RegistryUnavailable as exc:
            prepared[department_id] = PreparedRegistry(
                department_id, None, None, str(exc), "registry_unavailable"
            )
        except Exception as exc:
            prepared[department_id] = PreparedRegistry(
                department_id, None, None, str(exc), "registry_error"
            )
        else:
            prepared[department_id] = PreparedRegistry(department_id, adapter, source)
        entries.append(_registry_entry(department_id, prepared[department_id], registry.adapter))
    return prepared, entries


def _record_from_extract(extract: StoredRegistryExtract) -> RegistryRecord:
    return RegistryRecord(
        inn="",
        ogrn=None,
        number=extract.number,
        registry_number=extract.erul,
        activity=[],
        status=cast(Status, extract.status),
        issued_at=extract.issued_at,
        valid_to=extract.valid_to,
        authority=None,
        source=RegistrySource(
            dataset_id=None,
            url=None,
            published_at=extract.published_at,
            fetched_at=extract.fetched_at,
            sha256=extract.payload_sha256 or extract.extract.sha256,
            bytes=extract.extract.bytes,
        ),
    )


def _company_result(
    company: Company,
    licences: list[QualifiedType],
    prepared: dict[str, PreparedRegistry],
    state: CompanyState | None,
    *,
    rd_id: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    verdicts: list[str] = []
    unavailable = False
    has_baseline = state is not None and state.last_extract is not None
    for licence in licences:
        entry: dict[str, Any] = {
            "license_type": licence.license_type,
            "department": licence.department,
            "rd_id": rd_id,
            "verdict": "not_checked",
            "required": licence.required,
            "numbers_relation": None,
            "registry": None,
            "egrul": None,
            "notes": None,
        }
        egrul_licence = state.by_type.get(licence.license_type) if state else None
        if egrul_licence is not None:
            entry["egrul"] = {
                "number": egrul_licence.number,
                "issued_at": egrul_licence.issued_at,
                "valid_to": egrul_licence.valid_to,
                "activity": egrul_licence.activity,
                "authority": egrul_licence.authority,
                "last_seen": egrul_licence.last_seen,
                "from_state_run_id": state.last_run_id if state else None,
            }
        registry = prepared.get(licence.department)
        stored_extracts = [
            item
            for item in (state.registry_extracts if state else [])
            if item.license_type == licence.license_type and (rd_id is None or item.rd_id == rd_id)
        ]
        stored_extract = stored_extracts[-1] if stored_extracts else None
        if registry is None and stored_extract is not None and state is not None:
            entry["rd_id"] = stored_extract.rd_id
            record = _record_from_extract(stored_extract)
            if has_baseline:
                stored_verdict, stored_relation, stored_note = _verdict(
                    [record], egrul_licence, grace_days=licence.lag_grace_days
                )
            else:
                stored_verdict = "no_egrul_state"
                stored_relation = None
                stored_note = "состояния ЕГРЮЛ нет: сверка без базы"
            entry.update(
                {
                    "verdict": stored_verdict,
                    "numbers_relation": stored_relation,
                    "notes": stored_note,
                }
            )
            entry["registry"] = {
                "number": record.number,
                "registry_number": record.registry_number,
                "status": record.status,
                "issued_at": record.issued_at,
                "valid_to": record.valid_to,
                "activity": None,
                "authority": None,
                "source": record.source.as_event(),
            }
            verdicts.append(stored_verdict)
            rows.append(entry)
            continue
        if registry is None:
            entry["notes"] = "адаптер реестра не настроен или требует сохранённую карточку"
            verdicts.append("not_checked")
            rows.append(entry)
            continue
        if registry.error is not None or registry.adapter is None:
            entry["verdict"] = "not_checked"
            entry["notes"] = f"реестр недоступен: {registry.error}"
            verdicts.append("not_checked")
            unavailable = True
            errors.append(
                {
                    "code": registry.error_code or "registry_unavailable",
                    "message": f"{licence.department}: {registry.error}",
                }
            )
            rows.append(entry)
            continue
        records = [
            record
            for record in registry.adapter.lookup(company.inn)
            if match_types([licence], record.authority or "", record.activity)
        ]
        verdict: str
        relation: str | None
        note: str | None
        if not has_baseline:
            verdict = "no_egrul_state"
            relation = None
            note = "состояния ЕГРЮЛ нет: сверка без базы"
        else:
            verdict, relation, note = _verdict(
                records, egrul_licence, grace_days=licence.lag_grace_days
            )
        entry.update({"verdict": verdict, "numbers_relation": relation, "notes": note})
        if records:
            best = next((item for item in records if item.status == "active"), records[0])
            entry["registry"] = {
                "number": best.number,
                "registry_number": best.registry_number,
                "status": best.status,
                "issued_at": best.issued_at,
                "valid_to": best.valid_to,
                "activity": " | ".join(best.activity) or None,
                "authority": best.authority,
                "source": best.source.as_event(),
            }
        verdicts.append(verdict)
        rows.append(entry)

    if any(verdict in MISMATCH_VERDICTS for verdict in verdicts):
        status = "mismatch"
    elif unavailable or "not_checked" in verdicts:
        status = "partial"
    elif not has_baseline:
        status = "no_baseline"
    else:
        status = "ok"
    return (
        {
            "company_id": company.id,
            "inn": company.inn,
            "ogrn": company.ogrn,
            "status": status,
            "licenses": rows,
            "errors": errors,
        },
        rows,
    )


def _write_report(
    report_dir: Path,
    run_id: str,
    event: dict[str, Any],
    companies: list[dict[str, Any]],
    started_at: str,
) -> list[Path]:
    stamp = started_at[:7].replace("-", "/")
    base = report_dir / stamp
    base.mkdir(parents=True, exist_ok=True)
    json_path = base / f"{run_id}.json"
    json_path.write_text(json.dumps(event, ensure_ascii=False, indent=2), encoding="utf-8")
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(
        [
            "company_id",
            "inn",
            "license_type",
            "rd_id",
            "verdict",
            "registry_number",
            "egrul_number",
            "registry_status",
            "notes",
        ]
    )
    for company in companies:
        for row in company["licenses"]:
            registry = row.get("registry") or {}
            egrul = row.get("egrul") or {}
            writer.writerow(
                [
                    company["company_id"],
                    company["inn"],
                    row["license_type"],
                    row.get("rd_id") or "",
                    row["verdict"],
                    registry.get("number") or "",
                    egrul.get("number") or "",
                    registry.get("status") or "",
                    row.get("notes") or "",
                ]
            )
    csv_path = base / f"{run_id}.csv"
    csv_path.write_bytes("\ufeff".encode() + buffer.getvalue().encode("utf-8"))
    return [json_path, csv_path]


def run_reconcile(
    loaded: LoadedConfig,
    settings: ReconcileSettings,
    *,
    operation: str,
    rd_id: str | None = None,
) -> ReconcileResult:
    config = loaded.config
    run_id = _run_id()
    started = timestamp(settings.run.timezone)
    companies = [company for company in config.companies if company.enabled]
    inn_scope = frozenset(company.inn for company in companies)
    departments = sorted(
        {
            licence.department
            for company in companies
            for licence in resolve_types(config, company)
            if licence.department in config.license_types
        }
    )
    prepared, registry_entries = _prepare_registries(loaded, departments, inn_scope, settings)

    payload_companies: list[dict[str, Any]] = []
    by_verdict = {verdict: 0 for verdict in VERDICTS}
    totals = {
        name: 0
        for name in ("companies", "ok", "no_baseline", "mismatch", "partial", "skipped", "failed")
    }
    warnings: list[dict[str, str]] = []
    for registry in registry_entries:
        if registry["status"] == "stale":
            warnings.append(
                {
                    "code": "registry_stale",
                    "message": f"{registry['department']}: снапшот старше max_age_h",
                }
            )
        if registry["status"] == "unavailable":
            warnings.append(
                {
                    "code": str(registry["errors"][0]["code"])
                    if registry["errors"]
                    else "registry_unavailable",
                    "message": f"{registry['department']}: реестр недоступен",
                }
            )
    for company in companies:
        licences = resolve_types(config, company)
        state = load_state(state_path(settings.output_dir / "_state", company.id))
        company_payload, rows = _company_result(company, licences, prepared, state, rd_id=rd_id)
        if state is None or state.last_extract is None:
            warnings.append(
                {"code": "no_egrul_state", "message": f"{company.id}: состояния ЕГРЮЛ нет"}
            )
        for row in rows:
            by_verdict[row["verdict"]] = by_verdict.get(row["verdict"], 0) + 1
        totals["companies"] += 1
        totals[str(company_payload["status"])] += 1
        payload_companies.append(company_payload)
        log.info("reconcile.company", company_id=company.id, status=company_payload["status"])

    finished = timestamp(settings.run.timezone)
    event = envelope(
        run_id=run_id,
        version=__version__,
        mode="reconcile",
        started_at=started,
        finished_at=finished,
        loaded=loaded,
    )
    event.update(
        {
            "operation": operation,
            "registries": registry_entries,
            "totals": totals,
            "by_verdict": by_verdict,
            "companies": payload_companies,
            "warnings": warnings,
        }
    )
    report_paths: list[Path] = []
    if settings.emit_mode in ("file", "both"):
        report_paths = _write_report(settings.report_dir, run_id, event, payload_companies, started)
    written = emit(
        event,
        mode="reconcile",
        events_dir=settings.events_dir,
        emit_mode=settings.emit_mode,
        stdout=True,
    )
    artifacts = [str(path) for path in ([written] if written else []) + report_paths]

    had_errors = any(registry["status"] in ("unavailable",) for registry in registry_entries)
    if had_errors:
        code = 4
    elif totals["mismatch"] or totals["partial"]:
        code = 5 if settings.fail_on_mismatch else 6
    else:
        code = 0
    return ReconcileResult(event=event, exit_code=code, artifacts=artifacts)
