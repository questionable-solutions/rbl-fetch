"""`fetch` pipeline: EGRUL → PDF → licences → state → event (spec.md §8.1)."""

from __future__ import annotations

import random
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from rbl_fetch import __version__
from rbl_fetch.config.loader import LoadedConfig
from rbl_fetch.config.models import Company, QualifiedType, resolve_types
from rbl_fetch.egrul import CaptchaRequired, EgrulClient, EgrulError
from rbl_fetch.events import EmitMode, emit, envelope
from rbl_fetch.extract import ParsedExtract, parse_pdf
from rbl_fetch.matching import match_types, normalize
from rbl_fetch.registry_extract import ExtractOutcome, run_extracts
from rbl_fetch.state import (
    Change,
    CompanyState,
    LicenceRecord,
    diff,
    load_state,
    save_state,
    state_path,
    timestamp,
)
from rbl_fetch.storage import ExtractRef, Storage, sha256_bytes

log = structlog.get_logger()

EXTRACT_NUMBER = re.compile(r"[А-ЯA-Z]{2,4}\s?\d{2,4}-\d{2}-\d{6,}")


@dataclass
class RunResult:
    event: dict[str, Any]
    exit_code: int
    artifacts: list[str] = field(default_factory=list)


def _run_id() -> str:
    return f"{datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"


def _extract_meta(text: str) -> tuple[str, int]:
    match = EXTRACT_NUMBER.search(text)
    number = match.group(0).replace(" ", "") if match else "NA"
    pages = max(1, text.count("\f") + (0 if text.endswith("\f") else 1))
    return number, pages


def _department_patterns(licences: list[QualifiedType]) -> dict[str, list[str]]:
    patterns: dict[str, list[str]] = {}
    for licence in licences:
        patterns.setdefault(licence.department, [])
        patterns[licence.department].extend(licence.authority_any)
    return patterns


def _match(
    parsed: ParsedExtract, licences: list[QualifiedType]
) -> tuple[list[LicenceRecord], list[dict[str, Any]]]:
    patterns = _department_patterns(licences)
    records: list[LicenceRecord] = []
    unmatched: list[dict[str, Any]] = []
    for parsed_licence in parsed.licences:
        types = match_types(licences, parsed_licence.authority, [parsed_licence.activity])
        if not types:
            authority = normalize(parsed_licence.authority)
            candidates = [
                department
                for department, needles in patterns.items()
                if any(normalize(needle) in authority for needle in needles)
            ]
            unmatched.append(
                {
                    "number": parsed_licence.number,
                    "activity": parsed_licence.activity,
                    "authority": parsed_licence.authority,
                    "reason": "no_type_match" if candidates else "unknown_authority",
                    "department": candidates[0] if candidates else None,
                }
            )
            continue
        for licence in types:
            records.append(
                LicenceRecord(
                    license_type=licence.license_type,
                    department=licence.department,
                    number=parsed_licence.number,
                    issued_at=parsed_licence.issued_at,
                    valid_to=parsed_licence.valid_to,
                    activity=parsed_licence.activity,
                    authority=parsed_licence.authority,
                )
            )
    return records, unmatched


def _status_of(changes: list[Change], previous_exists: bool) -> str:
    kinds = {change.change for change in changes}
    if not previous_exists:
        return "new"
    if kinds & {"appeared", "changed", "disappeared"}:
        return "changed"
    return "no_changes"


def _store_egrul(
    storage: Storage,
    company: Company,
    payload: bytes,
    number: str,
    pages: int,
    changed: bool,
    tz: ZoneInfo,
) -> tuple[ExtractRef, bool, str | None, bool]:
    """Write the company's single EGRUL extract (spec.md §7.1); return ref, flags."""
    today = datetime.now(tz).date()
    directory = storage.egrul_directory(company.id, company.inn, today=today)
    safe_number = (number or "NA").replace("/", "-")
    target = directory / f"{company.inn}_EGRUL_{today.isoformat()}_{safe_number}.pdf"
    candidate = ExtractRef(
        path=storage.relative(target),
        sha256=sha256_bytes(payload),
        bytes=len(payload),
        pages=pages,
        number=number,
        date=today.isoformat(),
    )
    stored, previous, recovered = storage.store_egrul(
        company.id, company.inn, payload, candidate, changed=changed, today=today
    )
    if stored:
        return candidate, True, previous, recovered
    existing, _ = storage.egrul_current(directory)
    return existing or candidate, False, previous, recovered


def _process_company(
    storage: Storage,
    client: EgrulClient,
    company: Company,
    licences: list[QualifiedType],
    state_dir: Path,
    run_id: str,
    tz: ZoneInfo,
    *,
    loaded: LoadedConfig,
    skip_extracts: bool,
) -> tuple[dict[str, Any], int]:
    entry: dict[str, Any] = {
        "company_id": company.id,
        "inn": company.inn,
        "ogrn": company.ogrn,
        "status": "fetch_failed",
        "extract": None,
        "licenses": [],
        "unmatched": [],
        "storage": [],
        "registry_extracts": [],
        "missing_required": [],
        "warnings": [],
        "errors": [],
    }
    try:
        row = client.search(company.inn)
    except CaptchaRequired:
        entry["status"] = "captcha_required"
        return entry, 75
    except EgrulError as exc:
        entry["errors"].append({"code": "search_failed", "message": str(exc)})
        return entry, 0
    if row is None:
        entry["status"] = "not_found"
        return entry, 0

    try:
        payload = client.download(row)
    except CaptchaRequired:
        entry["status"] = "captcha_required"
        return entry, 75
    except EgrulError as exc:
        entry["errors"].append({"code": "fetch_failed", "message": str(exc)})
        return entry, 0

    try:
        parsed = parse_pdf(payload)
        text = parsed.text
    except Exception as exc:  # noqa: BLE001 - any pdfminer/parser failure is reported per company
        entry["status"] = "parse_failed"
        entry["errors"].append({"code": "parse_failed", "message": str(exc)})
        return entry, 0

    records, unmatched = _match(parsed, licences)
    matched_types = {record.license_type for record in records}
    now = timestamp(str(tz))
    previous = load_state(state_path(state_dir, company.id))
    changes, new_licences = diff(
        previous,
        records,
        run_id=run_id,
        now=now,
        scope={licence.license_type for licence in licences},
    )

    number, pages = _extract_meta(text)
    changed = any(change.change != "unchanged" for change in changes)
    ref, stored, previous_path, recovered = _store_egrul(
        storage, company, payload, number, pages, changed, tz
    )
    if recovered:
        entry["warnings"] = [
            {
                "code": "storage_recovered",
                "message": "current.json отсутствовал или указывал на удалённый файл; "
                "актуальная выписка восстановлена по самому свежему файлу",
            }
        ]

    entry["status"] = _status_of(changes, previous is not None)
    missing_required = [
        licence.license_type
        for licence in licences
        if licence.required and licence.license_type not in matched_types
    ]
    if missing_required:
        entry["status"] = "missing_required"
    entry["extract"] = ref.as_event(stored=stored, previous=previous_path)
    entry["licenses"] = [change.as_event() for change in changes]
    entry["unmatched"] = unmatched
    entry["missing_required"] = missing_required

    today = datetime.now(tz).date()
    records_by_type: dict[str, LicenceRecord] = {}
    for record in records:
        records_by_type.setdefault(record.license_type, record)
    outcomes: list[ExtractOutcome] = []
    if not skip_extracts:
        outcomes = run_extracts(
            loaded,
            storage,
            company,
            licences,
            records_by_type,
            previous,
            today=today,
            tz=tz,
        )
    entry["registry_extracts"] = [outcome.event for outcome in outcomes]
    entry["storage"] = [
        {
            "license_type": outcome.license_type,
            "stored": outcome.stored,
            "previous": outcome.previous,
        }
        for outcome in outcomes
    ]
    for outcome in outcomes:
        entry["warnings"].extend(outcome.warnings)
        if outcome.error is not None:
            entry["errors"].append(outcome.error)

    state = previous or CompanyState(company_id=company.id, inn=company.inn, ogrn=company.ogrn)
    state.last_run_id = run_id
    state.licences = new_licences
    touched_extracts = {outcome.license_type for outcome in outcomes}
    preserved = [
        item
        for item in (previous.registry_extracts if previous else [])
        if item.license_type not in touched_extracts
    ]
    state.registry_extracts = preserved + [
        outcome.state for outcome in outcomes if outcome.state is not None
    ]
    save_state(state_path(state_dir, company.id), state, ref, stored)
    return entry, 4 if any(outcome.error is not None for outcome in outcomes) else 0


def run_fetch(
    loaded: LoadedConfig,
    *,
    output_dir: Path | None = None,
    events_dir: Path | None = None,
    emit_mode: EmitMode | None = None,
    dry_run: bool | None = None,
    skip_extracts: bool = False,
) -> RunResult:
    config = loaded.config
    out = output_dir or config.run.output_dir
    events = events_dir or config.events.path
    mode: EmitMode = emit_mode or config.run.emit
    is_dry = config.run.dry_run if dry_run is None else dry_run
    run_id = _run_id()
    started = timestamp(config.run.timezone)
    tz = ZoneInfo(config.run.timezone)
    companies = [company for company in config.companies if company.enabled]
    state_dir = out / "_state"
    storage = Storage(out, config.storage)

    if is_dry:
        plan: list[dict[str, Any]] = []
        for company in companies:
            resolved = resolve_types(config, company)
            plan.append(
                {
                    "company_id": company.id,
                    "inn": company.inn,
                    "license_types": [licence.license_type for licence in resolved],
                    "registry_extracts": [
                        {
                            "license_type": licence.license_type,
                            "form": licence.extract_form,
                            "rd_id": next(iter(company.rd_ids(licence.license_type)), None),
                        }
                        for licence in resolved
                        if licence.extract_enabled and not skip_extracts
                    ],
                }
            )
        print(f"rbl-fetch: dry-run, {len(plan)} companies, output_dir={out}")
        for item in plan:
            print(f"  {item['company_id']} ({item['inn']}): {', '.join(item['license_types'])}")
            for extract in item["registry_extracts"]:
                print(
                    f"    registry extract: {extract['license_type']} "
                    f"form={extract['form']} rd_id={extract['rd_id'] or '—'}"
                )
        return RunResult(event={"mode": "fetch", "dry_run": True, "plan": plan}, exit_code=0)

    entries: list[dict[str, Any]] = []
    bucket = {name: 0 for name in ("ok", "changed", "skipped", "failed")}
    refused = 0
    partial = False
    with EgrulClient(config.egrul, config.run) as client:
        for index, company in enumerate(companies):
            licences = resolve_types(config, company)
            entry, code = _process_company(
                storage,
                client,
                company,
                licences,
                state_dir,
                run_id,
                tz,
                loaded=loaded,
                skip_extracts=skip_extracts,
            )
            entries.append(entry)
            status = str(entry["status"])
            if status in ("no_changes", "not_found"):
                bucket["ok"] += 1
            elif status in ("new", "changed", "missing_required"):
                bucket["changed"] += 1
            elif status == "skipped":
                bucket["skipped"] += 1
            else:
                bucket["failed"] += 1
            partial = partial or code == 4
            log.info("fetch.company", company_id=company.id, status=status)
            if code == 75:
                refused = 75
                break
            if index + 1 < len(companies):
                time.sleep(
                    config.run.rate_limit.min_interval_s
                    + random.uniform(0, config.run.rate_limit.jitter_s)
                )

    storage.prune_archive(config.run.retention_days)
    event = envelope(
        run_id=run_id,
        version=__version__,
        mode="fetch",
        started_at=started,
        finished_at=timestamp(config.run.timezone),
        loaded=loaded,
        schema_version=config.events.schema_version,
    )
    event.update(
        {
            "totals": {
                "companies": len(companies),
                "ok": bucket["ok"],
                "changed": bucket["changed"],
                "skipped": bucket["skipped"],
                "failed": bucket["failed"],
            },
            "companies": entries,
        }
    )
    written = emit(event, mode="fetch", events_dir=events, emit_mode=mode, stdout=True)
    artifacts = [str(written)] if written else []
    if refused:
        return RunResult(event=event, exit_code=refused, artifacts=artifacts)
    return RunResult(
        event=event,
        exit_code=_exit_code(bucket, len(companies), partial=partial),
        artifacts=artifacts,
    )


def _exit_code(bucket: dict[str, int], total: int, *, partial: bool = False) -> int:
    if bucket["failed"] and bucket["failed"] == total:
        return 5
    if bucket["failed"] or partial:
        return 4
    return 0
