"""Normalized registry and document contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from rbl_fetch.documents import DocumentStore

Status = Literal["active", "suspended", "terminated", "unknown"]


class RegistryUnavailable(Exception):
    """The source could not be obtained (network, missing file, offline without snapshot)."""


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
    store: DocumentStore
    offline: bool
    refresh: bool
    max_bytes: int
    timeout_s: float
    user_agent: str
    refresh_h: int
    max_age_h: int


@dataclass(frozen=True)
class ExtractRequest:
    inn: str
    license_type: str
    rd_id: str | None
    expected_erul: str | None = None
    expected_number: str | None = None
    company_name: str = ""
    ogrn: str | None = None
    user_agent: str = "rbl-fetch"
    timeout_s: float = 60.0


@dataclass(frozen=True)
class ExtractDocument:
    document_form: Literal["card", "pdf"]
    inn: str
    ogrn: str | None
    rd_id: str
    erul: str | None
    series: str | None
    number: str | None
    activity: str
    works: list[str]
    addresses: list[str]
    authority: str
    issued_at: str | None
    valid_to: str | None
    status_caption: str
    status: Status
    registry_version: str | None
    published_at: str | None
    payload: bytes
    payload_kind: Literal["html", "json", "pdf"]
    source: RegistrySource


class RegistryAdapter(Protocol):
    adapter_id: str
    mode: Literal["snapshot", "lookup", "file"]

    def prepare(self, ctx: RegistryContext) -> PreparedSource: ...

    def lookup(self, inn: str) -> list[RegistryRecord]: ...


@runtime_checkable
class RegistryExtractAdapter(Protocol):
    def extract(self, req: ExtractRequest) -> ExtractDocument: ...
