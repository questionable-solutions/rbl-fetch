"""Company state and change detection (spec.md §7.2)."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from rbl_fetch.matching import normalize
from rbl_fetch.storage import ExtractRef

SCHEMA_VERSION = 3
LEGACY_SCHEMAS = (2,)


@dataclass(frozen=True)
class LicenceRecord:
    license_type: str
    department: str
    number: str
    issued_at: str | None
    valid_to: str | None
    activity: str
    authority: str

    @property
    def fingerprint(self) -> str:
        key = "|".join(
            normalize(part or "")
            for part in (
                self.number,
                self.issued_at or "",
                self.valid_to or "",
                self.activity,
                self.authority,
            )
        )
        return hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass
class StoredLicence:
    license_type: str
    department: str
    fingerprint: str
    number: str
    issued_at: str | None
    valid_to: str | None
    activity: str
    authority: str
    first_seen: str
    last_seen: str
    status: str = "active"

    def as_event(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "issued_at": self.issued_at,
            "valid_to": self.valid_to,
            "activity": self.activity,
            "authority": self.authority,
        }

    def as_state(self) -> dict[str, Any]:
        return {
            "license_type": self.license_type,
            "department": self.department,
            "fingerprint": self.fingerprint,
            "number": self.number,
            "issued_at": self.issued_at,
            "valid_to": self.valid_to,
            "activity": self.activity,
            "authority": self.authority,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "status": self.status,
        }


@dataclass
class RegistryExtract:
    """One registry extract per licence type (spec.md §7.2, §7.6)."""

    license_type: str
    department: str
    document_form: str
    status: str
    status_caption: str
    path: str
    sha256: str
    bytes: int
    fetched_at: str
    rd_id: str | None = None
    erul: str | None = None
    number: str | None = None
    issued_at: str | None = None
    valid_to: str | None = None
    registry_version: str | None = None
    published_at: str | None = None
    stale: bool = False

    def as_state(self) -> dict[str, Any]:
        return {
            "license_type": self.license_type,
            "department": self.department,
            "document_form": self.document_form,
            "rd_id": self.rd_id,
            "erul": self.erul,
            "number": self.number,
            "issued_at": self.issued_at,
            "valid_to": self.valid_to,
            "status": self.status,
            "status_caption": self.status_caption,
            "registry_version": self.registry_version,
            "extract": {"path": self.path, "sha256": self.sha256, "bytes": self.bytes},
            "fetched_at": self.fetched_at,
            "published_at": self.published_at,
            "stale": self.stale,
        }

    def as_event(self, *, change: str, stored: bool, previous: str | None) -> dict[str, Any]:
        return {
            "license_type": self.license_type,
            "document_form": self.document_form,
            "rd_id": self.rd_id,
            "erul": self.erul,
            "status": self.status,
            "status_caption": self.status_caption,
            "registry_version": self.registry_version,
            "change": change,
            "path": self.path,
            "sha256": self.sha256,
            "stored": stored,
            "previous": previous,
            "stale": self.stale,
        }


@dataclass
class CompanyState:
    company_id: str
    inn: str
    ogrn: str | None = None
    last_run_id: str | None = None
    last_extract: ExtractRef | None = None
    stored: bool = False
    licences: list[StoredLicence] = field(default_factory=list)
    registry_extracts: list[RegistryExtract] = field(default_factory=list)

    @property
    def by_type(self) -> dict[str, StoredLicence]:
        return {item.license_type: item for item in self.licences}

    @property
    def registry_by_type(self) -> dict[str, RegistryExtract]:
        return {item.license_type: item for item in self.registry_extracts}

    def as_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "company_id": self.company_id,
            "inn": self.inn,
            "ogrn": self.ogrn,
            "last_run_id": self.last_run_id,
            "last_extract": self.last_extract.as_event(stored=self.stored, previous=None)["path"]
            if self.last_extract
            else None,
            "licenses": [item.as_state() for item in self.licences],
            "registry_extracts": [item.as_state() for item in self.registry_extracts],
        }


@dataclass(frozen=True)
class Change:
    license_type: str
    department: str
    change: str
    current: StoredLicence
    previous: dict[str, Any] | None

    def as_event(self) -> dict[str, Any]:
        return {
            "license_type": self.license_type,
            "department": self.department,
            "change": self.change,
            "license": self.current.as_event(),
            "previous": self.previous,
        }


def state_path(state_dir: Path, company_id: str) -> Path:
    return state_dir / f"{company_id}.json"


def _parse_extract(payload: dict[str, Any] | None) -> ExtractRef | None:
    if not payload or not payload.get("path"):
        return None
    return ExtractRef(
        path=str(payload["path"]),
        sha256=str(payload.get("sha256", "")),
        bytes=int(payload.get("bytes", 0) or 0),
        pages=payload.get("pages"),
        number=payload.get("number"),
        date=str(payload.get("date", "")),
    )


def load_state(path: Path) -> CompanyState | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    schema = payload.get("schema_version")
    if schema != SCHEMA_VERSION and schema not in LEGACY_SCHEMAS:
        raise ValueError(f"unsupported state schema: {schema!r}")
    licences = [
        StoredLicence(
            license_type=item["license_type"],
            department=item.get("department", item["license_type"].split(".")[0]),
            fingerprint=item.get("fingerprint", ""),
            number=item.get("number", ""),
            issued_at=item.get("issued_at"),
            valid_to=item.get("valid_to"),
            activity=item.get("activity", ""),
            authority=item.get("authority", ""),
            first_seen=item.get("first_seen", ""),
            last_seen=item.get("last_seen", ""),
            status=item.get("status", "active"),
        )
        for item in payload.get("licenses", [])
    ]
    return CompanyState(
        company_id=payload["company_id"],
        inn=payload.get("inn", ""),
        ogrn=payload.get("ogrn"),
        last_run_id=payload.get("last_run_id"),
        last_extract=_parse_extract(payload.get("last_extract")),
        stored=bool(payload.get("last_extract", {}).get("stored", True)),
        licences=licences,
        registry_extracts=[
            RegistryExtract(
                license_type=item["license_type"],
                department=item.get("department", item["license_type"].split(".")[0]),
                document_form=item.get("document_form", "card"),
                status=item.get("status", "unknown"),
                status_caption=item.get("status_caption", ""),
                path=str((item.get("extract") or {}).get("path", "")),
                sha256=str((item.get("extract") or {}).get("sha256", "")),
                bytes=int((item.get("extract") or {}).get("bytes", 0) or 0),
                fetched_at=item.get("fetched_at", ""),
                rd_id=item.get("rd_id"),
                erul=item.get("erul"),
                number=item.get("number"),
                issued_at=item.get("issued_at"),
                valid_to=item.get("valid_to"),
                registry_version=item.get("registry_version"),
                published_at=item.get("published_at"),
                stale=bool(item.get("stale", False)),
            )
            for item in payload.get("registry_extracts", [])
        ],
    )


def save_state(path: Path, state: CompanyState, extract: ExtractRef, stored: bool) -> None:
    state.last_extract = extract
    state.stored = stored
    payload = state.as_json()
    payload["last_extract"] = extract.as_event(stored=stored, previous=None)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def diff(
    previous: CompanyState | None,
    records: list[LicenceRecord],
    *,
    run_id: str,
    now: str,
    scope: set[str] | None = None,
) -> tuple[list[Change], list[StoredLicence]]:
    """Compare the new records with the stored state; return changes and the new licence list.

    ``scope`` limits the comparison to the licence types of this run: a filtered run
    must not mark the types it did not look at as disappeared.
    """
    old = previous.by_type if previous else {}
    changes: list[Change] = []
    updated: list[StoredLicence] = []
    touched: set[str] = set()
    for record in records:
        stored = StoredLicence(
            license_type=record.license_type,
            department=record.department,
            fingerprint=record.fingerprint,
            number=record.number,
            issued_at=record.issued_at,
            valid_to=record.valid_to,
            activity=record.activity,
            authority=record.authority,
            first_seen=old[record.license_type].first_seen if record.license_type in old else now,
            last_seen=now,
            status="active",
        )
        previous_licence = old.get(record.license_type)
        if previous_licence is None:
            change = "appeared"
        elif (
            previous_licence.status == "gone" or previous_licence.fingerprint != stored.fingerprint
        ):
            change = "changed"
        else:
            change = "unchanged"
        changes.append(
            Change(
                license_type=record.license_type,
                department=record.department,
                change=change,
                current=stored,
                previous=previous_licence.as_event() if previous_licence else None,
            )
        )
        updated.append(stored)
        touched.add(record.license_type)
    for license_type, licence in old.items():
        if license_type in touched or licence.status == "gone":
            continue
        if scope is not None and license_type not in scope:
            updated.append(licence)
            continue
        licence.status = "gone"
        updated.append(licence)
        changes.append(
            Change(
                license_type=license_type,
                department=licence.department,
                change="disappeared",
                current=licence,
                previous=licence.as_event(),
            )
        )
    return changes, updated


def timestamp(tz_name: str) -> str:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(tz_name)).isoformat(timespec="seconds")
