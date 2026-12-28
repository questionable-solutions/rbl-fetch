"""Persistent documents, pointers, archives and configurable layouts."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from rbl_fetch.config.models import Company, QualifiedType, StorageCfg
from rbl_fetch.documents import DocumentStore, build_document_store

CURRENT_NAME = "current.json"
ARCHIVE_DIR = "archive"


@dataclass(frozen=True)
class ExtractRef:
    path: str
    sha256: str
    bytes: int
    pages: int | None
    number: str | None
    date: str

    def as_event(self, *, stored: bool, previous: str | None) -> dict[str, object]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "bytes": self.bytes,
            "pages": self.pages,
            "number": self.number,
            "date": self.date,
            "stored": stored,
            "previous": previous,
        }


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class Storage:
    def __init__(self, cfg: StorageCfg, *, document_store: DocumentStore | None = None) -> None:
        self.cfg = cfg
        self.document_store = document_store or build_document_store(cfg)

    @property
    def root(self) -> str:
        return self.document_store.locate("")

    def directory(self, company: Company, licence: QualifiedType, year: int) -> PurePosixPath:
        return PurePosixPath(self._render(self.cfg.layout, company, year, licence=licence))

    def egrul_directory(self, company: Company, when: datetime) -> PurePosixPath:
        return PurePosixPath(self._render(self.cfg.egrul_layout, company, when.year, when=when))

    def _render(
        self,
        layout: str,
        company: Company,
        year: int,
        *,
        licence: QualifiedType | None = None,
        when: datetime | None = None,
    ) -> str:
        if "{company_name}" in layout and any(char in company.name for char in ("/", "\\", "\0")):
            raise ValueError(f"company {company.id!r} name contains a path separator or NUL")
        values = {
            "company_id": company.id,
            "company_name": company.name,
            "department": licence.department if licence else "",
            "license_type": licence.type_id if licence else "",
            "year": str(year),
            "extract_date": (when.date() if when else date.today()).isoformat(),
            "inn": company.inn,
        }
        rendered = layout.format(**values)
        parts = rendered.split("/")
        if (
            rendered.startswith("/")
            or "\\" in rendered
            or any(part in ("", ".", "..") for part in parts)
        ):
            raise ValueError(f"unsafe rendered storage layout for company {company.id!r}: {layout}")
        return rendered

    def document_path(self, path: PurePosixPath) -> str:
        return self.document_store.locate(path.as_posix())

    def write_json(self, path: str, payload: dict[str, Any]) -> str:
        location = self.document_store.locate(path)
        self.document_store.write(
            location, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        )
        return location

    def read_json(self, path: str) -> dict[str, Any] | None:
        location = self.document_store.locate(path)
        if not self.document_store.exists(location):
            return None
        payload = json.loads(self.document_store.read(location))
        return payload if isinstance(payload, dict) else None

    def current(self, directory: PurePosixPath) -> ExtractRef | None:
        return self._current(directory, self._read_pointer(directory))

    def _current(
        self, directory: PurePosixPath, payload: dict[str, Any] | None
    ) -> ExtractRef | None:
        if payload is not None:
            try:
                ref = self._ref_from_payload(payload["extract"])
                if self.document_store.exists(ref.path):
                    return ref
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return self._recover(directory)

    def _read_pointer(self, directory: PurePosixPath) -> dict[str, Any] | None:
        try:
            return self.read_json((directory / CURRENT_NAME).as_posix())
        except (OSError, ValueError):
            return None

    def _ref_from_payload(self, payload: Any) -> ExtractRef:
        if not isinstance(payload, dict):
            raise TypeError("extract must be an object")
        return ExtractRef(
            path=str(payload["path"]),
            sha256=str(payload["sha256"]),
            bytes=int(payload.get("bytes", 0)),
            pages=payload.get("pages"),
            number=payload.get("number"),
            date=str(payload.get("date", "")),
        )

    def _current_documents(
        self, directory: PurePosixPath, payload: dict[str, Any] | None, primary: ExtractRef
    ) -> list[ExtractRef]:
        if payload is None:
            return [primary]
        raw = payload.get("documents")
        if not isinstance(raw, list):
            return [primary]
        try:
            return [self._ref_from_payload(item) for item in raw]
        except (KeyError, TypeError, ValueError):
            return [primary]

    def _recover(self, directory: PurePosixPath) -> ExtractRef | None:
        parent = self.document_path(directory)
        candidates = [
            item
            for item in self.document_store.list(directory.as_posix())
            if item.location.rsplit("/", 1)[0] == parent
            and (item.location.endswith(".pdf") or item.location.endswith(".card.json"))
        ]
        if not candidates:
            return None
        newest = max(
            candidates,
            key=lambda item: (self._date_from_name(item.location), item.modified_at),
        )
        payload = self.document_store.read(newest.location)
        modified = datetime.fromtimestamp(newest.modified_at)
        return ExtractRef(
            path=newest.location,
            sha256=sha256_bytes(payload),
            bytes=len(payload),
            pages=None,
            number=self._number_from_name(newest.location),
            date=self._date_from_name(newest.location) or modified.date().isoformat(),
        )

    @staticmethod
    def _date_from_name(name: str) -> str:
        for part in name.split("_"):
            try:
                datetime.strptime(part, "%Y-%m-%d")
            except ValueError:
                continue
            return part
        return ""

    @staticmethod
    def _number_from_name(name: str) -> str | None:
        stem = name.removesuffix(".pdf").removesuffix(".card.json")
        return stem.split("_")[-1] or None

    def store(
        self,
        directory: PurePosixPath,
        payload: bytes,
        ref: ExtractRef,
        licence: QualifiedType | None,
        company_id: str,
        *,
        changed: bool,
    ) -> tuple[bool, str | None]:
        return self.store_documents(
            directory, {ref.path: payload}, ref, licence, company_id, changed=changed
        )

    def store_documents(
        self,
        directory: PurePosixPath,
        documents: dict[str, bytes],
        ref: ExtractRef,
        licence: QualifiedType | None,
        company_id: str,
        *,
        changed: bool,
    ) -> tuple[bool, str | None]:
        pointer = self._read_pointer(directory)
        current = self._current(directory, pointer)
        if current is not None and current.sha256 == ref.sha256:
            return False, None
        if current is not None and not changed and self.cfg.keep == "current":
            return False, None
        previous: str | None = None
        if current is not None and self.cfg.keep == "current":
            previous = self._archive(
                directory, self._current_documents(directory, pointer, current), current.path
            )
        for location, payload in documents.items():
            self.document_store.write(location, payload)
        self._write_pointer(directory, documents, ref, licence, company_id)
        return True, previous

    def _write_pointer(
        self,
        directory: PurePosixPath,
        documents: dict[str, bytes],
        ref: ExtractRef,
        licence: QualifiedType | None,
        company_id: str,
    ) -> None:
        payload: dict[str, Any] = {
            "schema_version": 2,
            "kind": "registry" if licence else "egrul",
            "company_id": company_id,
            "extract": ref.as_event(stored=True, previous=None),
            "documents": [
                {
                    "path": location,
                    "sha256": sha256_bytes(payload),
                    "bytes": len(payload),
                    "pages": None,
                    "number": ref.number,
                    "date": ref.date,
                }
                for location, payload in documents.items()
            ],
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        if licence is not None:
            payload.update({"department": licence.department, "license_type": licence.license_type})
        payload["extract"].pop("stored")
        payload["extract"].pop("previous")
        self.write_json((directory / CURRENT_NAME).as_posix(), payload)

    def _archive(
        self, directory: PurePosixPath, current: list[ExtractRef], primary_path: str
    ) -> str | None:
        archive_dir = directory / ARCHIVE_DIR
        primary_previous: str | None = None
        for ref in current:
            if not self.document_store.exists(ref.path):
                continue
            name = Path(ref.path).name
            destination = self.document_path(archive_dir / name)
            if self.document_store.exists(destination):
                source = Path(ref.path)
                destination = self.document_path(
                    archive_dir / f"{source.stem}_{int(time.time())}{source.suffix}"
                )
            self.document_store.move(ref.path, destination)
            if ref.path == primary_path:
                primary_previous = destination
        return primary_previous

    def prune_archive(self, retention_days: int) -> int:
        deadline = time.time() - retention_days * 86_400
        removed = 0
        for document in self.document_store.list():
            try:
                if f"/{ARCHIVE_DIR}/" in document.location and document.modified_at < deadline:
                    self.document_store.delete(document.location)
                    removed += 1
            except OSError:
                continue
        return removed
