"""Registry adapter contract (spec.md, Приложение C)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

Status = Literal["active", "suspended", "terminated", "unknown"]
DocumentForm = Literal["card", "pdf"]
PayloadKind = Literal["html", "json", "pdf"]


class RegistryUnavailable(Exception):
    """The source could not be obtained (network, missing file, offline without cache)."""


class RegistrySchemaMismatch(Exception):
    """The source does not match the adapter's expectations."""


@dataclass(frozen=True)
class RegistrySource:
    dataset_id: str | None
    url: str | None
    published_at: str | None
    fetched_at: str
    sha256: str
    bytes: int

    def as_event(self) -> dict[str, object]:
        return {
            "dataset_id": self.dataset_id,
            "url": self.url,
            "published_at": self.published_at,
            "fetched_at": self.fetched_at,
            "sha256": self.sha256,
            "bytes": self.bytes,
        }


@dataclass(frozen=True)
class RegistryRecord:
    inn: str
    ogrn: str | None
    number: str | None
    registry_number: str | None
    activity: list[str]
    status: Status
    issued_at: str | None
    valid_to: str | None
    authority: str | None
    source: RegistrySource


@dataclass(frozen=True)
class PreparedSource:
    source: RegistrySource
    stale: bool
    records_indexed: int
    path: str


@dataclass(frozen=True)
class RegistryContext:
    inn_scope: frozenset[str]
    cache_dir: Path
    offline: bool
    refresh: bool
    max_bytes: int
    timeout_s: float
    user_agent: str
    refresh_h: int
    max_age_h: int


@dataclass(frozen=True)
class ExtractRequest:
    """One registry record to fetch: ``rdId`` from ``companies[].registry_refs`` (spec.md §8.3)."""

    inn: str
    license_type: str
    department: str
    type_id: str
    rd_id: str | None
    expected_erul: str | None = None
    expected_number: str | None = None


@dataclass(frozen=True)
class ExtractDocument:
    """Adapter output "as is"; the caller checks ownership and writes the artefact (§8.3)."""

    document_form: DocumentForm
    rd_id: str
    erul: str | None
    number: str | None
    activity: str
    authority: str
    status_caption: str
    status: Status
    payload: bytes
    payload_kind: PayloadKind
    source: RegistrySource
    series: str | None = None
    works: list[str] = field(default_factory=list)
    addresses: list[str] = field(default_factory=list)
    license_date: str | None = None
    valid_to: str | None = None
    registry_version: str | None = None
    published_at: str | None = None
    company_inn: str | None = None
    company_ogrn: str | None = None
    company_name: str | None = None


class RegistryAdapter(Protocol):
    adapter_id: str
    mode: Literal["snapshot", "lookup", "file"]
    reconcile_supported: bool

    def prepare(self, ctx: RegistryContext) -> PreparedSource: ...

    def lookup(self, inn: str) -> list[RegistryRecord]: ...


class ExtractAdapter(Protocol):
    """A lookup adapter that can fetch a registry record by ``rdId`` (spec.md §8.3)."""

    def extract(self, request: ExtractRequest) -> ExtractDocument: ...
