"""Registry extracts taken during ``fetch``: one artefact per licence type (spec.md §7.6, §8.3).

The EGRUL extract confirms the *set* of licences; only the departmental registry says whether a
licence is still in force. So after the EGRUL part of a company is parsed and stored, every type
with ``registry.extract.enabled`` gets its own artefact: a registry record card (``card.json`` +
``card.html``) or a PDF dropped by a human, plus the requisites in ``card.json``.

Nothing here writes outside the type directory, and nothing here decides verdicts: ownership is
checked (INN/ЕРУЛ against the EGRUL record) so that a stale ``rdId`` cannot silently confirm
somebody else's licence.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import structlog

from rbl_fetch.config.loader import LoadedConfig
from rbl_fetch.config.models import Company, QualifiedType
from rbl_fetch.matching import numbers_relation
from rbl_fetch.registries import AdapterNotImplemented
from rbl_fetch.registries import build_adapter as build_adapter
from rbl_fetch.registries.base import (
    ExtractDocument,
    ExtractRequest,
    RegistrySchemaMismatch,
    RegistrySource,
    RegistryUnavailable,
)
from rbl_fetch.state import CompanyState, LicenceRecord, RegistryExtract
from rbl_fetch.storage import Storage, sha256_bytes

log = structlog.get_logger()

CARD_JSON_SCHEMA = 1
UNKNOWN_CAPTION = "статус из документа не определён"


@dataclass
class ExtractOutcome:
    license_type: str
    department: str
    event: dict[str, Any]
    state: RegistryExtract | None = None
    error: dict[str, str] | None = None
    warnings: list[dict[str, str]] = field(default_factory=list)
    stored: bool = False
    previous: str | None = None


def _unavailable_event(licence: QualifiedType) -> dict[str, Any]:
    return {
        "license_type": licence.license_type,
        "document_form": None,
        "rd_id": None,
        "erul": None,
        "status": "unknown",
        "status_caption": "",
        "registry_version": None,
        "change": "unavailable",
        "path": None,
        "sha256": None,
        "stored": False,
        "previous": None,
        "stale": False,
    }


def _age_hours(stamp: str | None, tz: ZoneInfo) -> float | None:
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return (datetime.now(tz) - parsed).total_seconds() / 3600


def _is_fresh(stamp: str | None, refresh_h: int, tz: ZoneInfo) -> bool:
    age = _age_hours(stamp, tz)
    return age is not None and age < refresh_h


def _is_stale(stamp: str | None, max_age_h: int, tz: ZoneInfo) -> bool:
    age = _age_hours(stamp, tz)
    return age is not None and age > max_age_h


def _primary_name(names: list[str] | tuple[str, ...], document_form: str) -> str | None:
    if document_form == "pdf":
        for name in names:
            if name.endswith(".pdf"):
                return name
    for name in names:
        if name.endswith(".card.json"):
            return name
    return next(iter(names), None)


def _change(document: ExtractDocument, previous: RegistryExtract | None) -> str:
    if previous is None:
        return "appeared"
    if previous.status != document.status:
        return "changed"
    if (previous.registry_version or "") != (document.registry_version or ""):
        return "changed"
    return "unchanged"


def _ownership_error(
    document: ExtractDocument, company: Company, expected: LicenceRecord | None
) -> str | None:
    """A stale ``rdId`` must not confirm somebody else's licence (spec.md §8.3, шаг 5)."""
    if document.company_inn and document.company_inn != company.inn:
        return f"ИНН в карточке {document.company_inn} не совпал с {company.inn}"
    expected_number = expected.number if expected is not None else None
    if not expected_number:
        return None
    relation = numbers_relation(document.erul or document.number, expected_number)
    if relation == "different":
        return (
            f"ЕРУЛ/номер {document.erul or document.number!r} не совпал "
            f"с выпиской ЕГРЮЛ {expected_number!r}"
        )
    return None


def _card_payload(
    document: ExtractDocument,
    company: Company,
    licence: QualifiedType,
    *,
    primary_path: str | None,
) -> dict[str, Any]:
    """``card.json`` schema 1 (spec.md §7.6): data stays in the perimeter, events get hashes."""
    payload: dict[str, Any] = {
        "schema_version": CARD_JSON_SCHEMA,
        "document_form": document.document_form,
        "source": {
            "adapter": licence.registry_adapter,
            "url": document.source.url,
            "fetched_at": document.source.fetched_at,
            "published_at": document.published_at or document.source.fetched_at,
            "sha256": document.source.sha256,
            "html_sha256": document.source.sha256 if document.payload_kind == "html" else None,
        },
        "company": {
            "inn": document.company_inn or company.inn,
            "ogrn": document.company_ogrn or company.ogrn,
            "name": document.company_name or company.name,
        },
        "license": {
            "rd_id": document.rd_id,
            "erul": document.erul,
            "series": document.series,
            "number": document.number,
            "issued_at": document.license_date,
            "valid_to": document.valid_to,
            "activity": document.activity,
            "works": document.works,
            "addresses": document.addresses,
            "authority": document.authority,
            "status_caption": document.status_caption,
            "status": document.status,
            "registry_version": document.registry_version,
        },
    }
    if primary_path is not None and document.document_form == "pdf":
        payload["extract"] = {"path": primary_path}
    return payload


def _pdf_document(
    company: Company,
    licence: QualifiedType,
    expected: LicenceRecord | None,
) -> tuple[ExtractDocument | None, list[dict[str, str]], str | None]:
    """Fallback for ``form: pdf``: the extract is a file dropped by a human (§7.6)."""
    assert licence.extract_path is not None
    mask = f"{company.inn}_{licence.department}_{licence.type_id}*.pdf"
    candidates = sorted(
        (item for item in licence.extract_path.glob(mask) if item.is_file()),
        key=lambda item: item.stat().st_mtime,
    )
    if not candidates:
        return (
            None,
            [],
            f"по маске {licence.extract_path / mask} нет файла выписки",
        )
    warnings: list[dict[str, str]] = []
    if len(candidates) > 1:
        warnings.append(
            {
                "code": "extract_multiple_files",
                "message": f"{licence.license_type}: несколько файлов по маске, "
                f"взят самый свежий {candidates[-1].name}",
            }
        )
    chosen = candidates[-1]
    payload = chosen.read_bytes()
    fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
    published_at = datetime.fromtimestamp(chosen.stat().st_mtime).astimezone()
    document = ExtractDocument(
        document_form="pdf",
        rd_id=company.rd_ids(licence.license_type)[0]
        if company.rd_ids(licence.license_type)
        else "",
        erul=expected.number if expected else None,
        number=expected.number if expected else None,
        activity=expected.activity if expected else "",
        authority=expected.authority if expected else "",
        status_caption=UNKNOWN_CAPTION,
        status="unknown",
        payload=payload,
        payload_kind="pdf",
        source=RegistrySource(
            dataset_id=None,
            url=None,
            published_at=published_at.isoformat(timespec="seconds"),
            fetched_at=fetched_at,
            sha256=sha256_bytes(payload),
            bytes=len(payload),
        ),
        license_date=expected.issued_at if expected else None,
        valid_to=expected.valid_to if expected else None,
        published_at=published_at.isoformat(timespec="seconds"),
        company_inn=company.inn,
        company_ogrn=company.ogrn,
        company_name=company.name,
    )
    return document, warnings, None


def run_extracts(
    loaded: LoadedConfig,
    storage: Storage,
    company: Company,
    licences: list[QualifiedType],
    records: dict[str, LicenceRecord],
    state: CompanyState | None,
    *,
    today: date,
    tz: ZoneInfo,
) -> list[ExtractOutcome]:
    targets = [licence for licence in licences if licence.extract_enabled]
    if not targets:
        return []
    config = loaded.config
    adapters: dict[str, Any] = {}
    outcomes: list[ExtractOutcome] = []
    for licence in targets:
        registry_cfg = config.license_types[licence.department].registry
        if licence.department not in adapters:
            try:
                adapters[licence.department] = build_adapter(
                    registry_cfg,
                    user_agent=config.run.user_agent,
                    timeout_s=config.run.timeouts.read_s,
                )
            except AdapterNotImplemented:
                adapters[licence.department] = None
        adapter = adapters[licence.department]
        outcomes.append(
            _one_extract(
                storage,
                company,
                licence,
                adapter,
                records.get(licence.license_type),
                state.registry_by_type.get(licence.license_type) if state else None,
                today=today,
                tz=tz,
            )
        )
    return outcomes


def _one_extract(
    storage: Storage,
    company: Company,
    licence: QualifiedType,
    adapter: Any,
    expected: LicenceRecord | None,
    previous: RegistryExtract | None,
    *,
    today: date,
    tz: ZoneInfo,
) -> ExtractOutcome:
    directory = storage.directory(company.id, company.inn, licence, today.year, today=today)
    current = storage.registry_current(directory)
    warnings: list[dict[str, str]] = []

    if (
        previous is not None
        and current is not None
        and _is_fresh(previous.fetched_at, licence.extract_refresh_h, tz)
    ):
        event = previous.as_event(change="unchanged", stored=False, previous=None)
        event["stale"] = _is_stale(previous.fetched_at, licence.extract_max_age_h, tz)
        return ExtractOutcome(
            license_type=licence.license_type,
            department=licence.department,
            event=event,
            state=previous,
        )

    rd_ids = company.rd_ids(licence.license_type)
    if len(rd_ids) > 1:
        warnings.append(
            {
                "code": "extract_multiple_refs",
                "message": f"{licence.license_type}: ссылок {len(rd_ids)}, взята первая "
                f"({rd_ids[0]}); один тип — один актуальный артефакт (§7.6)",
            }
        )
    rd_id = rd_ids[0] if rd_ids else None
    document: ExtractDocument | None = None
    error_code: str | None = None
    error_message: str | None = None

    if licence.extract_form in ("auto", "card"):
        if adapter is None or not hasattr(adapter, "extract"):
            error_code = "extract_unavailable"
            error_message = (
                f"адаптер {licence.registry_adapter!r} не умеет карточку записи реестра"
            )
        elif rd_id is None:
            error_code = "extract_unavailable"
            error_message = (
                "rd_id_missing: у типа нет записи в companies[].registry_refs, а поиск "
                "реестра не возвращает идентификатор записи (Приложение E.3)"
            )
        else:
            try:
                document = adapter.extract(
                    ExtractRequest(
                        inn=company.inn,
                        license_type=licence.license_type,
                        department=licence.department,
                        type_id=licence.type_id,
                        rd_id=rd_id,
                        expected_erul=expected.number if expected else None,
                        expected_number=expected.number if expected else None,
                    )
                )
            except RegistrySchemaMismatch as exc:
                error_code = "registry_schema_mismatch"
                error_message = str(exc)
            except RegistryUnavailable as exc:
                error_code = "extract_unavailable"
                error_message = str(exc)
            except Exception as exc:  # noqa: BLE001 - one type must not kill the company
                error_code = "extract_unavailable"
                error_message = f"{type(exc).__name__}: {exc}"

    if document is None and licence.extract_form in ("auto", "pdf"):
        if licence.extract_path is None:
            error_code = error_code or "extract_unavailable"
            error_message = error_message or "form: pdf без registry.extract.path"
        else:
            document, file_warnings, file_error = _pdf_document(company, licence, expected)
            warnings.extend(file_warnings)
            if file_error is not None:
                error_code = error_code or "extract_unavailable"
                error_message = error_message or f"file_missing: {file_error}"

    if document is not None:
        mismatch = _ownership_error(document, company, expected)
        if mismatch is not None:
            return ExtractOutcome(
                license_type=licence.license_type,
                department=licence.department,
                event=_unavailable_event(licence),
                state=previous,
                error={"code": "extract_mismatch", "message": mismatch},
                warnings=warnings,
            )

    if document is None:
        event = _unavailable_event(licence)
        if previous is not None and current is not None:
            # The artefact stays: it is registry data, not a run failure (§7.6).
            event = previous.as_event(change="unchanged", stored=False, previous=None)
            event["stale"] = _is_stale(previous.fetched_at, licence.extract_max_age_h, tz)
        return ExtractOutcome(
            license_type=licence.license_type,
            department=licence.department,
            event=event,
            state=previous,
            error={"code": error_code or "extract_unavailable", "message": error_message or ""},
            warnings=warnings,
        )

    if document.status == "unknown":
        warnings.append(
            {
                "code": "extract_unknown_status",
                "message": f"{licence.license_type}: статус {document.status_caption!r} "
                "не сматчился status_map, статус не выдумывается",
            }
        )

    base = f"{company.inn}_{licence.department}_{licence.type_id}_{today.isoformat()}"
    card_json_name = f"{base}.card.json"
    if document.document_form == "pdf":
        primary_name = f"{base}.pdf"
        primary_path = storage.relative(directory / primary_name)
        payload = _card_payload(document, company, licence, primary_path=primary_path)
        files = [
            (primary_name, document.payload),
            (card_json_name, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")),
        ]
    else:
        primary_name = card_json_name
        payload = _card_payload(document, company, licence, primary_path=None)
        files = [
            (card_json_name, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")),
            (f"{base}.card.html", document.payload),
        ]

    change = _change(document, previous)
    pointer = {
        "company_id": company.id,
        "department": licence.department,
        "license_type": licence.license_type,
        "document_form": document.document_form,
        "rd_id": document.rd_id,
        "erul": document.erul,
        "number": document.number,
        "status": document.status,
        "status_caption": document.status_caption,
        "registry_version": document.registry_version,
        "source": document.source.as_event(),
        "fetched_at": document.source.fetched_at,
        "published_at": document.published_at or document.source.fetched_at,
        "updated_at": datetime.now(tz).isoformat(timespec="seconds"),
    }
    stored, previous_path = storage.store_registry(
        directory,
        files,
        pointer,
        changed=change in ("appeared", "changed"),
        primary=primary_name,
    )

    written = storage.registry_current(directory)
    names = list(written.files) if written is not None else [name for name, _ in files]
    stored_name = _primary_name(names, document.document_form) or primary_name
    artifact = directory / stored_name
    artifact_payload = artifact.read_bytes() if artifact.is_file() else document.payload
    event_state = RegistryExtract(
        license_type=licence.license_type,
        department=licence.department,
        document_form=document.document_form,
        status=document.status,
        status_caption=document.status_caption,
        path=storage.relative(artifact),
        sha256=sha256_bytes(artifact_payload),
        bytes=len(artifact_payload),
        fetched_at=document.source.fetched_at,
        rd_id=document.rd_id,
        erul=document.erul,
        number=document.number,
        issued_at=document.license_date,
        valid_to=document.valid_to,
        registry_version=document.registry_version,
        published_at=document.published_at or document.source.fetched_at,
        stale=False,
    )
    log.info(
        "fetch.registry_extract",
        company_id=company.id,
        license_type=licence.license_type,
        status=document.status,
        stored=stored,
    )
    return ExtractOutcome(
        license_type=licence.license_type,
        department=licence.department,
        event=event_state.as_event(
            change=change, stored=stored, previous=previous_path
        ),
        state=event_state,
        warnings=warnings,
        stored=stored,
        previous=previous_path,
    )
