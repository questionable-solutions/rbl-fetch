"""Extract storage: one current PDF per type directory plus ``archive/`` (spec.md §7.1)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from rbl_fetch.config.models import QualifiedType, StorageCfg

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
    def __init__(self, output_dir: Path, cfg: StorageCfg) -> None:
        self.output_dir = output_dir
        self.cfg = cfg

    # -- layout ---------------------------------------------------------
    def directory(self, company_id: str, inn: str, licence: QualifiedType, year: int) -> Path:
        values = {
            "company_id": company_id,
            "department": licence.department,
            "license_type": licence.type_id,
            "year": str(year),
            "extract_date": date.today().isoformat(),
            "inn": inn,
        }
        rendered = self.cfg.layout.format(**values)
        return self.output_dir / rendered

    def relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.output_dir).as_posix()
        except ValueError:
            return path.as_posix()

    # -- current pointer ------------------------------------------------
    def current(self, directory: Path) -> ExtractRef | None:
        pointer = directory / CURRENT_NAME
        if pointer.is_file():
            try:
                payload = json.loads(pointer.read_text(encoding="utf-8"))
                extract = payload["extract"]
                candidate = self.output_dir / str(extract["path"])
                if candidate.is_file():
                    return ExtractRef(
                        path=str(extract["path"]),
                        sha256=str(extract["sha256"]),
                        bytes=int(extract.get("bytes", candidate.stat().st_size)),
                        pages=extract.get("pages"),
                        number=extract.get("number"),
                        date=str(extract.get("date", "")),
                    )
            except (OSError, ValueError, KeyError):
                pass
        recovered = self._recover(directory)
        return recovered

    def _recover(self, directory: Path) -> ExtractRef | None:
        if not directory.is_dir():
            return None
        candidates = [item for item in directory.glob("*.pdf") if item.is_file()]
        if not candidates:
            return None
        newest = max(
            candidates,
            key=lambda item: (self._date_from_name(item.name), item.stat().st_mtime),
        )
        payload = newest.read_bytes()
        date = (
            self._date_from_name(newest.name)
            or datetime.fromtimestamp(newest.stat().st_mtime).date().isoformat()
        )
        return ExtractRef(
            path=self.relative(newest),
            sha256=sha256_bytes(payload),
            bytes=len(payload),
            pages=None,
            number=self._number_from_name(newest.name),
            date=date,
        )

    @staticmethod
    def _date_from_name(name: str) -> str:
        parts = name.split("_")
        for part in parts:
            try:
                datetime.strptime(part, "%Y-%m-%d")
            except ValueError:
                continue
            return part
        return ""

    @staticmethod
    def _number_from_name(name: str) -> str | None:
        stem = name.removesuffix(".pdf")
        return stem.split("_")[-1] or None

    def _write_pointer(
        self, directory: Path, ref: ExtractRef, licence: QualifiedType, company_id: str
    ) -> None:
        payload = {
            "schema_version": 1,
            "company_id": company_id,
            "department": licence.department,
            "license_type": licence.license_type,
            "extract": {
                "path": ref.path,
                "sha256": ref.sha256,
                "bytes": ref.bytes,
                "pages": ref.pages,
                "number": ref.number,
                "date": ref.date,
            },
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self._atomic_rename_payload(
            directory / CURRENT_NAME,
            json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    # -- storing --------------------------------------------------------
    def store(
        self,
        directory: Path,
        payload: bytes,
        ref: ExtractRef,
        licence: QualifiedType,
        company_id: str,
        *,
        changed: bool,
    ) -> tuple[bool, str | None]:
        """Store the extract if needed; return ``(stored, previous_relative_path)``."""
        current = self.current(directory)
        if current is not None and current.sha256 == ref.sha256:
            return False, None
        if current is not None and not changed and self.cfg.keep == "current":
            return False, None
        directory.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / ref.path
        # Archive first: the new extract often has the very same file name
        # (same INN, date and extract number), so writing before archiving
        # would move the fresh bytes into archive/ and leave a dangling pointer.
        previous: str | None = None
        if current is not None and self.cfg.keep == "current":
            previous = self._archive(directory, current)
        self._atomic_rename_payload(target, payload)
        self._write_pointer(directory, ref, licence, company_id)
        return True, previous

    def _atomic_rename_payload(self, target: Path, payload: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with part.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, target)

    def _archive(self, directory: Path, current: ExtractRef) -> str | None:
        source = self.output_dir / current.path
        if not source.is_file():
            return None
        archive_dir = directory / ARCHIVE_DIR
        archive_dir.mkdir(parents=True, exist_ok=True)
        destination = archive_dir / source.name
        if destination.exists():
            destination = archive_dir / f"{source.stem}_{int(time.time())}.pdf"
        shutil.move(str(source), str(destination))
        return self.relative(destination)

    def prune_archive(self, retention_days: int) -> int:
        deadline = time.time() - retention_days * 86_400
        removed = 0
        for path in self.output_dir.rglob(f"{ARCHIVE_DIR}/*.pdf"):
            try:
                if path.stat().st_mtime < deadline:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed
