"""Fetch EGRUL and registry documents, then update state and events."""

from __future__ import annotations

import json
import os
import random
import re
import secrets
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from rbl_fetch import __version__
from rbl_fetch.config.loader import LoadedConfig
from rbl_fetch.config.models import (
    Company,
    Config,
    EgrulCfg,
    QualifiedType,
    RegistryExtractCfg,
    RunCfg,
    StorageCfg,
    resolve_types,
)
from rbl_fetch.egrul import CaptchaRequired, EgrulClient, EgrulError
from rbl_fetch.events import EmitMode, emit, envelope
from rbl_fetch.extract import ParsedExtract, parse_pdf
from rbl_fetch.matching import match_types, normalize
from rbl_fetch.registry_extracts import fetch_registry_extracts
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


@dataclass(frozen=True)
class FetchSettings:
    output_dir: Path
    events_dir: Path
    emit_mode: EmitMode
    dry_run: bool
    run: RunCfg
    egrul: EgrulCfg
    storage: StorageCfg
    extract: RegistryExtractCfg | None = None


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
) -> tuple[ExtractRef, bool, str | None]:
    """Store the single company-level EGRUL document."""
    now = datetime.now(tz)
    directory = storage.egrul_directory(company, now)
    today = now.date().isoformat()
    safe_number = number.replace("/", "-")
    target = directory / f"{company.inn}_EGRUL_{today}_{safe_number}.pdf"
    ref = ExtractRef(
        path=storage.document_path(target),
        sha256=sha256_bytes(payload),
        bytes=len(payload),
        pages=pages,
        number=number,
        date=today,
    )
    stored, previous = storage.store(directory, payload, ref, None, company.id, changed=changed)
    if not stored:
        ref = storage.current(directory) or ref
    return ref, stored, previous


def _process_company(
    config: Config,
    storage: Storage,
    client: EgrulClient | None,
    company: Company,
    licences: list[QualifiedType],
    settings: FetchSettings,
    state_dir: Path,
    run_id: str,
    tz: ZoneInfo,
    *,
    include_egrul: bool,
    include_extracts: bool,
    rd_id: str | None,
) -> tuple[dict[str, Any], int]:
    entry: dict[str, Any] = {
        "company_id": company.id,
        "inn": company.inn,
        "ogrn": company.ogrn,
        "status": "fetch_failed" if include_egrul else "no_changes",
        "extract": None,
        "licenses": [],
        "unmatched": [],
        "registry_extracts": [],
        "storage": [],
        "errors": [],
    }
    previous = load_state(state_path(state_dir, company.id))
    state = previous or CompanyState(company_id=company.id, inn=company.inn, ogrn=company.ogrn)

    if include_egrul:
        assert client is not None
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
        except Exception as exc:
            entry["status"] = "parse_failed"
            entry["errors"].append({"code": "parse_failed", "message": str(exc)})
            return entry, 0

        records, unmatched = _match(parsed, licences)
        matched_types = {record.license_type for record in records}
        changes, new_licences = diff(
            previous,
            records,
            run_id=run_id,
            now=timestamp(str(tz)),
            scope={licence.license_type for licence in licences},
        )
        number, pages = _extract_meta(text)
        changed = any(change.change != "unchanged" for change in changes)
        ref, stored, previous_path = _store_egrul(
            storage, company, payload, number, pages, changed, tz
        )
        has_baseline = previous is not None and previous.last_extract is not None
        entry["status"] = _status_of(changes, has_baseline)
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
        state.last_run_id = run_id
        state.last_extract = ref
        state.stored = stored
        state.licences = new_licences

    extracted = None
    if include_extracts:
        extracted = fetch_registry_extracts(
            config,
            storage,
            company,
            licences,
            previous,
            settings.run,
            datetime.now(tz),
            rd_id=rd_id,
            extract=settings.extract,
            required=not include_egrul,
        )
        entry["registry_extracts"] = extracted.entries
        entry["errors"].extend(extracted.errors)
        entry["_warnings"] = extracted.warnings
        entry["storage"] = [
            {
                "license_type": item["license_type"],
                "stored": item["stored"],
                "previous": item["previous"],
            }
            for item in extracted.entries
        ]
        completed = {(item.license_type, item.rd_id) for item in extracted.stored}
        state.registry_extracts = [
            item
            for item in state.registry_extracts
            if (item.license_type, item.rd_id) not in completed
        ] + extracted.stored
        if extracted.errors:
            entry["status"] = "partial"
        elif not include_egrul and any(
            item["change"] in ("appeared", "changed") for item in extracted.entries
        ):
            entry["status"] = "changed"

    if include_egrul or (extracted is not None and extracted.stored):
        save_state(state_path(state_dir, company.id), state)
    return entry, 0


def _write_manifest(output_dir: Path, event: dict[str, Any]) -> Path:
    target = output_dir / "_manifests" / f"{event['run_id']}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    manifest = {
        "run_id": event["run_id"],
        "companies": [
            {
                "company_id": company["company_id"],
                "extract": company.get("extract"),
                "registry_extracts": company.get("registry_extracts", []),
            }
            for company in event["companies"]
        ],
    }
    with part.open("w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, target)
    return target


def run_fetch(
    loaded: LoadedConfig,
    settings: FetchSettings,
    *,
    operation: str,
    include_egrul: bool = True,
    include_extracts: bool = True,
    rd_id: str | None = None,
) -> RunResult:
    if not include_egrul and not include_extracts:
        raise ValueError("a fetch operation must include EGRUL or registry extracts")
    config = loaded.config
    run = settings.run
    out = settings.output_dir
    run_id = _run_id()
    started = timestamp(run.timezone)
    tz = ZoneInfo(run.timezone)
    companies = [company for company in config.companies if company.enabled]
    state_dir = out / "_state"

    if settings.dry_run:
        plan: list[dict[str, Any]] = [
            {
                "company_id": company.id,
                "inn": company.inn,
                "license_types": [
                    licence.license_type for licence in resolve_types(config, company)
                ],
                "registry_extracts": [
                    licence.license_type
                    for licence in resolve_types(config, company)
                    if include_extracts
                    and (
                        settings.extract is not None
                        or config.license_types[licence.department].registry.extract.enabled
                    )
                ]
                if include_extracts
                else [],
                "rd_id": rd_id,
            }
            for company in companies
        ]
        event = {
            "mode": "fetch",
            "operation": operation,
            "dry_run": True,
            "output_dir": str(out),
            "plan": plan,
        }
        print(f"rbl-fetch: dry-run, {len(plan)} companies, output_dir={out}")
        for item in plan:
            print(f"  {item['company_id']} ({item['inn']}): {', '.join(item['license_types'])}")
        return RunResult(event=event, exit_code=0)

    storage = Storage(out, settings.storage)
    entries: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []
    bucket = {name: 0 for name in ("ok", "changed", "skipped", "failed", "partial")}
    refused = 0
    with ExitStack() as stack:
        client = stack.enter_context(EgrulClient(settings.egrul, run)) if include_egrul else None
        for index, company in enumerate(companies):
            licences = resolve_types(config, company)
            entry, code = _process_company(
                config,
                storage,
                client,
                company,
                licences,
                settings,
                state_dir,
                run_id,
                tz,
                include_egrul=include_egrul,
                include_extracts=include_extracts,
                rd_id=rd_id,
            )
            warnings.extend(entry.pop("_warnings", []))
            entries.append(entry)
            status = str(entry["status"])
            if status in ("no_changes", "not_found"):
                bucket["ok"] += 1
            elif status in ("new", "changed", "missing_required"):
                bucket["changed"] += 1
            elif status == "skipped":
                bucket["skipped"] += 1
            elif status == "partial":
                bucket["partial"] += 1
            else:
                bucket["failed"] += 1
            log.info("fetch.company", company_id=company.id, status=status)
            if code == 75:
                refused = 75
                break
            if include_egrul and index + 1 < len(companies):
                time.sleep(
                    run.rate_limit.min_interval_s + random.uniform(0, run.rate_limit.jitter_s)
                )

    storage.prune_archive(run.retention_days)
    event = envelope(
        run_id=run_id,
        version=__version__,
        mode="fetch",
        started_at=started,
        finished_at=timestamp(run.timezone),
        loaded=loaded,
    )
    event.update(
        {
            "operation": operation,
            "totals": {
                "companies": len(companies),
                "ok": bucket["ok"],
                "changed": bucket["changed"],
                "skipped": bucket["skipped"],
                "failed": bucket["failed"],
                "partial": bucket["partial"],
            },
            "companies": entries,
            "warnings": warnings,
        }
    )
    written = emit(
        event,
        mode="fetch",
        events_dir=settings.events_dir,
        emit_mode=settings.emit_mode,
        stdout=True,
    )
    artifacts = [str(written)] if written else []
    if settings.storage.write_manifest:
        artifacts.append(str(_write_manifest(out, event)))
    if refused:
        return RunResult(event=event, exit_code=refused, artifacts=artifacts)
    code = _exit_code(bucket, len(companies))
    if bucket["partial"] and code == 0:
        code = 4
    return RunResult(event=event, exit_code=code, artifacts=artifacts)


def _exit_code(bucket: dict[str, int], total: int) -> int:
    if bucket["failed"] and bucket["failed"] == total:
        return 5
    if bucket["failed"]:
        return 4
    return 0
