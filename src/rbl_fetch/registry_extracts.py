"""Fetch and store per-type registry documents for the ``fetch`` operation."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote

from rbl_fetch.config.models import Company, Config, QualifiedType, RegistryExtractCfg, RunCfg
from rbl_fetch.matching import normalize
from rbl_fetch.registries import build_adapter
from rbl_fetch.registries.base import (
    ExtractDocument,
    ExtractRequest,
    RegistryExtractAdapter,
    RegistrySchemaMismatch,
    RegistrySource,
    Status,
)
from rbl_fetch.state import CompanyState, StoredRegistryExtract
from rbl_fetch.storage import ExtractRef, Storage, sha256_bytes


@dataclass
class RegistryExtractionResult:
    entries: list[dict[str, Any]] = field(default_factory=list)
    stored: list[StoredRegistryExtract] = field(default_factory=list)
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    last_card_at: float | None = None


def fetch_registry_extracts(
    config: Config,
    storage: Storage,
    company: Company,
    licences: list[QualifiedType],
    previous: CompanyState | None,
    run: RunCfg,
    when: datetime,
    *,
    rd_id: str | None = None,
    extract: RegistryExtractCfg | None = None,
    required: bool = False,
) -> RegistryExtractionResult:
    result = RegistryExtractionResult()
    for licence in licences:
        registry = config.license_types[licence.department].registry
        extract_cfg = extract or registry.extract
        if not required and not extract_cfg.enabled:
            continue
        refs = [
            ref.rd_id for ref in company.registry_refs if ref.license_type == licence.license_type
        ]
        if (
            registry.adapter == "rostrans_lookup"
            and not refs
            and rd_id is None
            and extract_cfg.form == "card"
        ):
            _error(result, licence, "rd_id_missing", "registry reference with rd_id is missing")
            continue
        old_items = [
            item
            for item in (previous.registry_extracts if previous else [])
            if item.license_type == licence.license_type and (rd_id is None or item.rd_id == rd_id)
        ]
        rd_ids: list[str | None] = [rd_id] if rd_id is not None else list(refs) or [None]
        for selected_rd_id in rd_ids:
            old = next(
                (item for item in old_items if item.rd_id == (selected_rd_id or "")),
                old_items[0] if len(old_items) == 1 else None,
            )
            try:
                document = _document(
                    config,
                    company,
                    licence,
                    selected_rd_id,
                    old,
                    run,
                    result,
                    extract_cfg,
                )
                _check_owner(document, company, old)
                _store(storage, company, licence, document, old, when, result)
            except Exception as exc:
                _error(
                    result,
                    licence,
                    _error_reason(exc),
                    str(exc),
                    rd_id=selected_rd_id,
                )
    return result


def _document(
    config: Config,
    company: Company,
    licence: QualifiedType,
    rd_id: str | None,
    old: StoredRegistryExtract | None,
    run: RunCfg,
    result: RegistryExtractionResult,
    extract: RegistryExtractCfg,
) -> ExtractDocument:
    registry = config.license_types[licence.department].registry
    form = extract.form
    card_error: Exception | None = None
    if form in ("card", "auto"):
        try:
            adapter = build_adapter(registry)
            if not isinstance(adapter, RegistryExtractAdapter):
                raise ValueError("config_extract_unsupported")
            if result.last_card_at is not None:
                time.sleep(max(0.0, 1.0 - (time.monotonic() - result.last_card_at)))
            try:
                return adapter.extract(
                    ExtractRequest(
                        inn=company.inn,
                        license_type=licence.license_type,
                        rd_id=rd_id,
                        expected_erul=old.erul if old else None,
                        expected_number=old.number if old else None,
                        company_name=company.name,
                        ogrn=company.ogrn,
                        user_agent=run.user_agent,
                        timeout_s=run.timeouts.read_s,
                    )
                )
            finally:
                result.last_card_at = time.monotonic()
        except Exception as exc:
            card_error = exc
            if form == "card":
                raise
    if extract.path is not None:
        return _pdf_document(company, licence, extract, old, result, rd_id)
    if card_error:
        raise card_error
    raise ValueError("extract_file_missing: registry.extract.path is not configured")


def _pdf_document(
    company: Company,
    licence: QualifiedType,
    cfg: RegistryExtractCfg,
    old: StoredRegistryExtract | None,
    result: RegistryExtractionResult,
    rd_id: str | None,
) -> ExtractDocument:
    assert cfg.path is not None
    pattern = f"{company.inn}_{licence.department}_{licence.type_id}*.pdf"
    candidates = sorted(
        (path for path in cfg.path.glob(pattern) if path.is_file()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise ValueError("file_missing")
    if len(candidates) > 1:
        result.warnings.append(
            {
                "code": "extract_multiple_files",
                "message": f"{licence.license_type}: selected the newest matching PDF",
            }
        )
    path = candidates[0]
    payload = path.read_bytes()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    source = RegistrySource(
        dataset_id=None,
        url=None,
        published_at=None,
        fetched_at=now,
        sha256=sha256_bytes(payload),
        bytes=len(payload),
    )
    return ExtractDocument(
        document_form="pdf",
        inn=company.inn,
        ogrn=company.ogrn,
        rd_id=(old.rd_id if old and old.rd_id else rd_id or ""),
        erul=old.erul if old else None,
        series=None,
        number=old.number if old else None,
        activity=licence.title,
        works=[],
        addresses=[],
        authority=licence.department_title,
        issued_at=old.issued_at if old else None,
        valid_to=old.valid_to if old else None,
        status_caption=old.status_caption if old else "",
        status=cast(Status, old.status) if old else "unknown",
        registry_version=old.registry_version if old else None,
        published_at=None,
        payload=payload,
        payload_kind="pdf",
        source=source,
    )


def _check_owner(
    document: ExtractDocument, company: Company, old: StoredRegistryExtract | None
) -> None:
    if document.inn != company.inn:
        raise ValueError("extract_mismatch: INN differs from the company")
    if old and old.erul and document.erul:
        if normalize(old.erul) != normalize(document.erul):
            raise ValueError("extract_mismatch: ERUL differs from the stored licence")
    elif (
        old
        and old.number
        and document.number
        and normalize(old.number) != normalize(document.number)
    ):
        raise ValueError("extract_mismatch: licence number differs from the stored licence")


def _store(
    storage: Storage,
    company: Company,
    licence: QualifiedType,
    document: ExtractDocument,
    old: StoredRegistryExtract | None,
    when: datetime,
    result: RegistryExtractionResult,
) -> None:
    directory = storage.directory(company, licence, when.year)
    refs = [ref for ref in company.registry_refs if ref.license_type == licence.license_type]
    if len(refs) > 1:
        directory = directory / "refs" / quote(document.rd_id, safe="")
    stem = f"{company.inn}_{licence.department}_{licence.type_id}_{when.date().isoformat()}"
    card_location = storage.document_path(directory / f"{stem}.card.json")
    suffix = "card.html" if document.document_form == "card" else "pdf"
    document_location = storage.document_path(directory / f"{stem}.{suffix}")
    card = {
        "schema_version": 1,
        "document_form": document.document_form,
        "source": {
            "adapter": "rostrans_lookup" if document.document_form == "card" else "file_pdf",
            "url": document.source.url,
            "fetched_at": document.source.fetched_at,
            "published_at": document.published_at,
            "sha256": document.source.sha256,
            "html_sha256": document.source.sha256 if document.payload_kind == "html" else None,
        },
        "company": {"inn": company.inn, "ogrn": company.ogrn, "name": company.name},
        "license": {
            "rd_id": document.rd_id,
            "erul": document.erul,
            "series": document.series,
            "number": document.number,
            "issued_at": document.issued_at,
            "valid_to": document.valid_to,
            "activity": document.activity,
            "works": document.works,
            "addresses": document.addresses,
            "authority": document.authority,
            "status_caption": document.status_caption,
            "status": document.status,
            "registry_version": document.registry_version,
        },
        "document": {"path": document_location, "sha256": sha256_bytes(document.payload)},
    }
    card_payload = json.dumps(card, ensure_ascii=False, indent=2).encode("utf-8")
    primary_location = card_location if document.document_form == "card" else document_location
    primary_payload = card_payload if document.document_form == "card" else document.payload
    ref = ExtractRef(
        path=primary_location,
        sha256=sha256_bytes(primary_payload),
        bytes=len(primary_payload),
        pages=None,
        number=document.number,
        date=when.date().isoformat(),
    )
    changed = (
        old is None
        or old.status != document.status
        or old.registry_version != document.registry_version
        or old.payload_sha256 != document.source.sha256
    )
    stored, previous_path = storage.store_documents(
        directory,
        {card_location: card_payload, document_location: document.payload},
        ref,
        licence,
        company.id,
        changed=changed,
    )
    if not stored:
        ref = storage.current(directory) or ref
    change = "appeared" if old is None else ("changed" if changed else "unchanged")
    state = StoredRegistryExtract(
        license_type=licence.license_type,
        department=licence.department,
        document_form=document.document_form,
        rd_id=document.rd_id,
        erul=document.erul,
        number=document.number,
        issued_at=document.issued_at,
        valid_to=document.valid_to,
        status=document.status,
        status_caption=document.status_caption,
        registry_version=document.registry_version,
        extract=ref,
        fetched_at=(
            old.fetched_at if old is not None and not stored else document.source.fetched_at
        ),
        published_at=document.published_at,
        payload_sha256=document.source.sha256,
        stale=False,
    )
    result.stored.append(state)
    result.entries.append(
        {
            "license_type": licence.license_type,
            "document_form": document.document_form,
            "rd_id": document.rd_id,
            "erul": document.erul,
            "status": document.status,
            "status_caption": document.status_caption,
            "registry_version": document.registry_version,
            "change": change,
            **ref.as_event(stored=stored, previous=previous_path),
            "stale": False,
        }
    )


def _error_reason(exc: Exception) -> str:
    if isinstance(exc, RegistrySchemaMismatch):
        return "registry_schema_mismatch"
    message = str(exc)
    for code in (
        "rd_id_missing",
        "extract_mismatch",
        "extract_ambiguous",
        "extract_not_found",
        "file_missing",
        "config_extract_unsupported",
    ):
        if message.startswith(code):
            return code
    return "extract_unavailable"


def _error(
    result: RegistryExtractionResult,
    licence: QualifiedType,
    reason: str,
    message: str,
    *,
    rd_id: str | None = None,
) -> None:
    result.errors.append({"code": reason, "message": f"{licence.license_type}: {message}"})
    result.entries.append(
        {
            "license_type": licence.license_type,
            "document_form": None,
            "rd_id": rd_id,
            "erul": None,
            "status": "unknown",
            "status_caption": None,
            "registry_version": None,
            "change": "unavailable",
            "path": None,
            "sha256": None,
            "stored": False,
            "previous": None,
            "stale": False,
            "reason": reason,
        }
    )
