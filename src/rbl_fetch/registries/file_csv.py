"""Local CSV export adapter (spec.md §4.3.6)."""

from __future__ import annotations

import csv
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from rbl_fetch.registries.base import (
    PreparedSource,
    RegistryContext,
    RegistryRecord,
    RegistrySchemaMismatch,
    RegistrySource,
    RegistryUnavailable,
    Status,
)

DEFAULT_STATUS_MAP: dict[str, tuple[str, ...]] = {
    "terminated": ("прекращ", "недейств", "аннулир"),
    "suspended": ("приостанов",),
    "active": ("действ",),
}
# Most specific first: «Действие прекращено» and «Приостановлено действие лицензии» both contain
# «действ», so a naive first-match would call them active.
STATUS_PRIORITY = ("terminated", "suspended", "active")
ISO_FIELDS = ("issued_at", "valid_to")


def normalize_status(value: str, mapping: dict[str, list[str]] | None) -> Status:
    haystack = value.strip().lower()
    if not haystack:
        return "unknown"
    table = mapping or {key: list(values) for key, values in DEFAULT_STATUS_MAP.items()}
    for status in STATUS_PRIORITY:
        if any(needle.lower() in haystack for needle in table.get(status) or []):
            return status  # type: ignore[return-value]
    return "unknown"


def normalize_date(value: str) -> str | None:
    text = value.strip()
    for template in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, template).date().isoformat()
        except ValueError:
            continue
    return None


class FileCsvAdapter:
    adapter_id = "file_csv"
    mode: Literal["snapshot", "lookup", "file"] = "file"
    reconcile_supported = True

    def __init__(
        self,
        path: Path,
        mapping: dict[str, str],
        *,
        delimiter: str = ",",
        encoding: str = "utf-8",
        activity_separator: str = ";",
        status_map: dict[str, list[str]] | None = None,
        dataset_id: str | None = None,
    ) -> None:
        self.path = path
        self.mapping = mapping
        self.delimiter = delimiter
        self.encoding = encoding
        self.activity_separator = activity_separator
        self.status_map = status_map
        self.dataset_id = dataset_id
        self._index: dict[str, list[RegistryRecord]] = {}
        self._source: RegistrySource | None = None

    def prepare(self, ctx: RegistryContext) -> PreparedSource:
        if not self.path.is_file():
            raise RegistryUnavailable(f"registry file not found: {self.path}")
        raw = self.path.read_bytes()
        stat = self.path.stat()
        source = RegistrySource(
            dataset_id=self.dataset_id,
            url=None,
            published_at=datetime.fromtimestamp(stat.st_mtime)
            .astimezone()
            .isoformat(timespec="seconds"),
            fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            sha256=hashlib.sha256(raw).hexdigest(),
            bytes=len(raw),
        )
        parsed = list(
            csv.DictReader(
                raw.decode(self.encoding).lstrip("\ufeff").splitlines(),
                delimiter=self.delimiter,
            )
        )
        if parsed:
            header = set(parsed[0])
            missing = [column for column in self.mapping.values() if column not in header]
            if missing:
                raise RegistrySchemaMismatch(f"{self.path.name}: missing columns {missing}")
        index: dict[str, list[RegistryRecord]] = {}
        for row in parsed:
            record = self._record(row, source)
            if record is not None:
                index.setdefault(record.inn, []).append(record)
        self._index = index
        self._source = source
        age_s = max(0.0, datetime.now().timestamp() - stat.st_mtime)
        stale = age_s > ctx.max_age_h * 3600
        return PreparedSource(
            source=source,
            stale=stale,
            records_indexed=sum(len(items) for items in index.values()),
            path=str(self.path),
        )

    def _record(self, row: dict[str, Any], source: RegistrySource) -> RegistryRecord | None:
        def cell(field: str) -> str:
            column = self.mapping.get(field)
            return str(row.get(column, "") or "").strip() if column else ""

        inn = cell("inn")
        if not inn:
            return None
        works = cell("activity") or cell("works")
        activity = [item.strip() for item in works.split(self.activity_separator) if item.strip()]
        return RegistryRecord(
            inn=inn,
            ogrn=cell("ogrn") or None,
            number=cell("number") or None,
            registry_number=cell("registry_number") or cell("number") or None,
            activity=activity,
            status=normalize_status(cell("status"), self.status_map),
            issued_at=normalize_date(cell("issued_at")),
            valid_to=normalize_date(cell("valid_to")) or (cell("valid_to") or None),
            authority=cell("authority") or None,
            source=source,
        )

    def lookup(self, inn: str) -> list[RegistryRecord]:
        return list(self._index.get(inn, []))
