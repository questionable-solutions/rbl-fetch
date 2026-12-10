"""Artefact storage: one EGRUL extract per company, registry extracts per type.

The EGRUL extract lives in the company root (``storage.egrul_layout``) and describes the whole
organisation; registry extracts live in the type directory (``storage.layout``) and describe one
licence (spec.md §7.1, §7.6). Both slots use the same ``current.json`` pointer with
``schema_version: 2`` and a ``kind`` discriminator: ``egrul`` or ``registry``.

Superseded files move to ``archive/`` before the replacement is written: the new file usually has
exactly the same name (same entity, date and document number), so writing first and archiving
second would move the fresh bytes into ``archive/`` and leave the pointer dangling.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from rbl_fetch.config.models import QualifiedType, StorageCfg

CURRENT_NAME = "current.json"
ARCHIVE_DIR = "archive"
POINTER_SCHEMA = 2
EGRUL_SUFFIX = ".pdf"
CARD_SUFFIXES = (".card.json", ".card.html", ".pdf")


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


@dataclass(frozen=True)
class ArtifactRef:
    """One file of a registry artefact (card.json, card.html or the PDF document)."""

    path: str
    sha256: str
    bytes: int

    def as_event(self) -> dict[str, object]:
        return {"path": self.path, "sha256": self.sha256, "bytes": self.bytes}


@dataclass(frozen=True)
class RegistryCurrent:
    """What already lies in a type directory, per ``current.json`` or recovery."""

    document_form: str | None
    files: tuple[str, ...]
    sha256: str | None
    status: str | None
    registry_version: str | None
    fetched_at: str | None
    recovered: bool


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _date_from_name(name: str) -> str:
    for part in name.replace(".", "_").replace("-", "_").split("_"):
        if len(part) == 8 and part.isdigit():
            return f"{part[:4]}-{part[4:6]}-{part[6:]}"
    for part in name.split("_"):
        try:
            datetime.strptime(part, "%Y-%m-%d")
        except ValueError:
            continue
        return part
    return ""


class Storage:
    def __init__(self, output_dir: Path, cfg: StorageCfg) -> None:
        self.output_dir = output_dir
        self.cfg = cfg

    # -- layout ---------------------------------------------------------
    def directory(
        self, company_id: str, inn: str, licence: QualifiedType, year: int, *, today: date
    ) -> Path:
        """Directory of the registry extract for one type (spec.md §7.6)."""
        values = {
            "company_id": company_id,
            "department": licence.department,
            "license_type": licence.type_id,
            "year": str(year),
            "extract_date": today.isoformat(),
            "inn": inn,
        }
        return self.output_dir / self.cfg.layout.format(**values)

    def egrul_directory(self, company_id: str, inn: str, *, today: date) -> Path:
        """Directory of the single EGRUL extract of a company (spec.md §7.1)."""
        values = {
            "company_id": company_id,
            "inn": inn,
            "year": str(today.year),
            "extract_date": today.isoformat(),
        }
        return self.output_dir / self.cfg.egrul_layout.format(**values)

    def relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.output_dir).as_posix()
        except ValueError:
            return path.as_posix()

    # -- EGRUL extract ---------------------------------------------------
    def egrul_current(self, directory: Path) -> tuple[ExtractRef | None, bool]:
        """Current EGRUL extract of a company; the flag reports a recovery from files."""
        pointer = directory / CURRENT_NAME
        if pointer.is_file():
            try:
                payload = json.loads(pointer.read_text(encoding="utf-8"))
                if payload.get("kind", "egrul") != "egrul":
                    raise ValueError("pointer is not an EGRUL extract")
                extract = payload["extract"]
                candidate = self.output_dir / str(extract["path"])
                if candidate.is_file():
                    return (
                        ExtractRef(
                            path=str(extract["path"]),
                            sha256=str(extract["sha256"]),
                            bytes=int(extract.get("bytes", candidate.stat().st_size)),
                            pages=extract.get("pages"),
                            number=extract.get("number"),
                            date=str(extract.get("date", "")),
                        ),
                        False,
                    )
            except (OSError, ValueError, KeyError):
                pass
        recovered = self._recover_egrul(directory)
        return recovered, recovered is not None

    def _recover_egrul(self, directory: Path) -> ExtractRef | None:
        if not directory.is_dir():
            return None
        candidates = [
            item
            for item in directory.glob(f"*{EGRUL_SUFFIX}")
            if item.is_file() and item.name != CURRENT_NAME
        ]
        if not candidates:
            return None
        newest = max(
            candidates, key=lambda item: (_date_from_name(item.name), item.stat().st_mtime)
        )
        payload = newest.read_bytes()
        return ExtractRef(
            path=self.relative(newest),
            sha256=sha256_bytes(payload),
            bytes=len(payload),
            pages=None,
            number=newest.stem.split("_")[-1] or None,
            date=_date_from_name(newest.name)
            or datetime.fromtimestamp(newest.stat().st_mtime).date().isoformat(),
        )

    def store_egrul(
        self,
        company_id: str,
        inn: str,
        payload: bytes,
        ref: ExtractRef,
        *,
        changed: bool,
        today: date,
    ) -> tuple[bool, str | None, bool]:
        """Store the company's EGRUL extract; return ``(stored, previous, recovered)``."""
        directory = self.egrul_directory(company_id, inn, today=today)
        current, recovered = self.egrul_current(directory)
        if current is not None and current.sha256 == ref.sha256:
            return False, None, recovered
        if current is not None and not changed and self.cfg.keep == "current":
            return False, None, recovered
        directory.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / ref.path
        previous: str | None = None
        if current is not None and self.cfg.keep == "current":
            previous = self._archive(directory, [Path(current.path).name])
        self._atomic_write(target, payload)
        self._write_json(
            directory / CURRENT_NAME,
            {
                "schema_version": POINTER_SCHEMA,
                "kind": "egrul",
                "company_id": company_id,
                "extract": {
                    "path": ref.path,
                    "sha256": ref.sha256,
                    "bytes": ref.bytes,
                    "pages": ref.pages,
                    "number": ref.number,
                    "date": ref.date,
                },
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            },
        )
        return True, previous, recovered

    # -- registry artefact -----------------------------------------------
    def registry_current(self, directory: Path) -> RegistryCurrent | None:
        """Current registry artefact of a type directory (spec.md §7.6)."""
        pointer = directory / CURRENT_NAME
        if pointer.is_file():
            try:
                payload = json.loads(pointer.read_text(encoding="utf-8"))
                if payload.get("kind") == "registry":
                    extract = payload.get("extract") or {}
                    files = tuple(str(name) for name in payload.get("files") or [])
                    if files and all((directory / name).is_file() for name in files):
                        return RegistryCurrent(
                            document_form=payload.get("document_form"),
                            files=files,
                            sha256=extract.get("sha256"),
                            status=payload.get("status"),
                            registry_version=payload.get("registry_version"),
                            fetched_at=payload.get("fetched_at"),
                            recovered=False,
                        )
            except (OSError, ValueError, KeyError):
                pass
        return self._recover_registry(directory)

    def _recover_registry(self, directory: Path) -> RegistryCurrent | None:
        if not directory.is_dir():
            return None
        candidates = [
            item
            for item in directory.iterdir()
            # 0.2 kept EGRUL copies in type directories; they are not registry artefacts
            # (§7.1) and must not be adopted as one.
            if item.is_file()
            and item.name.endswith(CARD_SUFFIXES)
            and "_EGRUL_" not in item.name
        ]
        if not candidates:
            return None
        newest = max(
            candidates, key=lambda item: (_date_from_name(item.name), item.stat().st_mtime)
        )
        stem = newest.name
        for suffix in CARD_SUFFIXES:
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        files = tuple(
            item.name
            for item in sorted(directory.iterdir())
            if item.is_file() and item.name.startswith(stem + ".")
        )
        primary = next((name for name in files if name.endswith(".card.json")), newest.name)
        payload = (directory / primary).read_bytes()
        return RegistryCurrent(
            document_form="pdf" if primary.endswith(".pdf") else "card",
            files=files,
            sha256=sha256_bytes(payload),
            status=None,
            registry_version=None,
            fetched_at=None,
            recovered=True,
        )

    def store_registry(
        self,
        directory: Path,
        files: list[tuple[str, bytes]],
        pointer: dict[str, Any],
        *,
        changed: bool,
        primary: str,
    ) -> tuple[bool, str | None]:
        """Write a registry artefact; return ``(stored, previous_relative_path)``."""
        current = self.registry_current(directory)
        names = [name for name, _ in files]
        payloads = dict(files)
        if current is not None and primary in current.files:
            if not changed and self.cfg.keep == "current":
                return False, None
            existing = (directory / primary).read_bytes()
            if sha256_bytes(existing) == sha256_bytes(payloads[primary]):
                return False, None
        directory.mkdir(parents=True, exist_ok=True)
        previous: str | None = None
        if current is not None and self.cfg.keep == "current":
            previous = self._archive(directory, list(current.files))
        for name in names:
            self._atomic_write(directory / name, payloads[name])
        self._write_json(
            directory / CURRENT_NAME,
            {**pointer, "schema_version": POINTER_SCHEMA, "kind": "registry", "files": names},
        )
        return True, previous

    # -- helpers ---------------------------------------------------------
    def _atomic_write(self, target: Path, payload: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with part.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, target)

    def _write_json(self, target: Path, payload: dict[str, Any]) -> None:
        self._atomic_write(
            target, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        )

    def _archive(self, directory: Path, names: list[str]) -> str | None:
        """Move the superseded files into ``archive/``; return the first moved path."""
        archive_dir = directory / ARCHIVE_DIR
        first: str | None = None
        for name in names:
            source = directory / name
            if not source.is_file():
                continue
            archive_dir.mkdir(parents=True, exist_ok=True)
            destination = archive_dir / name
            if destination.exists():
                destination = (
                    archive_dir / f"{Path(name).stem}_{int(time.time())}{Path(name).suffix}"
                )
            shutil.move(str(source), str(destination))
            first = first or self.relative(destination)
        return first

    def prune_archive(self, retention_days: int) -> int:
        deadline = time.time() - retention_days * 86_400
        removed = 0
        for path in self.output_dir.rglob(f"{ARCHIVE_DIR}/*"):
            if not path.is_file():
                continue
            try:
                if path.stat().st_mtime < deadline:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed
