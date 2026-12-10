"""ФСТЭК open-data snapshot adapter (two CSV sets: reg1 ТЗКИ, reg2 СЗКИ).

Source: https://reestr.fstec.ru/ (App. D). The file is fetched with a browser UA,
stored in the snapshot cache and filtered by the INNs of the current run.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from rbl_fetch.registries.base import (
    PreparedSource,
    RegistryContext,
    RegistryRecord,
    RegistrySchemaMismatch,
    RegistrySource,
    RegistryUnavailable,
    Status,
)
from rbl_fetch.registries.file_csv import normalize_date, normalize_status

FSTEC_AUTHORITY = "ФСТЭК России"
COLUMNS = {
    "number": "Регистрационный номер лицензии",
    "issued_at": "Дата предоставления лицензии",
    "valid_to": "Срок действия лицензии",
    "ogrn": "ОГРН или ОГРИП лицензиата",
    "inn": "ИНН лицензиата",
    "activity": "Виды работ, услуг по лицензируемому виду деятельности",
    "status": "Статус",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class FstecSnapshotAdapter:
    adapter_id = "fstec_snapshot"
    mode: Literal["snapshot", "lookup", "file"] = "snapshot"
    reconcile_supported = True

    def __init__(
        self,
        url: str,
        dataset_id: str | None,
        *,
        status_map: dict[str, list[str]] | None = None,
        activity_separator: str = ",",
    ) -> None:
        self.url = url
        self.dataset_id = dataset_id or "fstec-reg1"
        self.status_map = status_map
        self.activity_separator = activity_separator
        self._index: dict[str, list[RegistryRecord]] = {}
        self._source: RegistrySource | None = None

    # -- cache ----------------------------------------------------------
    def _cache_root(self, ctx: RegistryContext) -> Path:
        return ctx.cache_dir / "fstec" / self.dataset_id

    def _load_latest(self, root: Path) -> dict[str, object] | None:
        pointer = root / "latest.json"
        if not pointer.is_file():
            return None
        try:
            payload = json.loads(pointer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _write_latest(self, root: Path, payload: dict[str, object]) -> None:
        root.mkdir(parents=True, exist_ok=True)
        part = root / "latest.json.part"
        part.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(part, root / "latest.json")

    def _download(self, ctx: RegistryContext, root: Path) -> dict[str, object]:
        request = urllib.request.Request(  # noqa: S310 - https URL from the config
            self.url,
            headers={"User-Agent": ctx.user_agent, "Referer": "https://reestr.fstec.ru/"},
        )
        limit = min(ctx.max_bytes, 64 * 1024 * 1024)
        digest = hashlib.sha256()
        buffer = io.BytesIO()
        with urllib.request.urlopen(request, timeout=ctx.timeout_s) as response:  # noqa: S310
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                buffer.write(chunk)
                if buffer.tell() > limit:
                    raise RegistryUnavailable(f"snapshot exceeds max_bytes={limit}")
        payload = buffer.getvalue()
        published = datetime.now(UTC).isoformat(timespec="seconds")
        stamp = datetime.now().strftime("%Y-%m-%d")
        folder = root / stamp
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{self.dataset_id}.csv"
        part = target.with_name(target.name + ".part")
        part.write_bytes(payload)
        os.replace(part, target)
        latest: dict[str, object] = {
            "dataset_id": self.dataset_id,
            "url": self.url,
            "sha256": digest.hexdigest(),
            "bytes": len(payload),
            "fetched_at": _now(),
            "published_at": published,
            "path": target.relative_to(ctx.cache_dir).as_posix(),
        }
        self._write_latest(root, latest)
        return latest

    # -- adapter --------------------------------------------------------
    def prepare(self, ctx: RegistryContext) -> PreparedSource:
        root = self._cache_root(ctx)
        latest = self._load_latest(root)
        fresh = False
        if latest is not None:
            try:
                fetched = datetime.fromisoformat(str(latest["fetched_at"]))
                age_h = (datetime.now().astimezone() - fetched).total_seconds() / 3600
                fresh = age_h < ctx.refresh_h
            except (KeyError, ValueError):
                fresh = False
        if ctx.refresh or not fresh:
            if ctx.offline:
                if latest is None:
                    raise RegistryUnavailable("offline: no cached ФСТЭК snapshot")
            else:
                latest = self._download(ctx, root)
        if latest is None:
            raise RegistryUnavailable("no ФСТЭК snapshot available")
        path = ctx.cache_dir / str(latest["path"])
        if not path.is_file():
            raise RegistryUnavailable(f"cached snapshot is missing: {path}")
        raw = path.read_bytes()
        rows = list(
            csv.DictReader(
                raw.decode("utf-8-sig").splitlines(),
                delimiter=",",
            )
        )
        if rows:
            missing = [column for column in COLUMNS.values() if column not in rows[0]]
            if missing:
                raise RegistrySchemaMismatch(f"ФСТЭК snapshot lacks columns: {missing}")
        source = RegistrySource(
            dataset_id=self.dataset_id,
            url=self.url,
            published_at=str(latest.get("published_at") or "") or None,
            fetched_at=str(latest["fetched_at"]),
            sha256=str(latest["sha256"]),
            bytes=int(str(latest["bytes"])),
        )
        index: dict[str, list[RegistryRecord]] = {}
        for row in rows:
            inn = (row.get(COLUMNS["inn"]) or "").strip()
            if inn not in ctx.inn_scope:
                continue
            works = (row.get(COLUMNS["activity"]) or "").strip()
            record = RegistryRecord(
                inn=inn,
                ogrn=(row.get(COLUMNS["ogrn"]) or "").strip() or None,
                number=(row.get(COLUMNS["number"]) or "").strip() or None,
                registry_number=(row.get(COLUMNS["number"]) or "").strip() or None,
                activity=[
                    item.strip() for item in works.split(self.activity_separator) if item.strip()
                ],
                status=normalize_status(row.get(COLUMNS["status"]) or "", self.status_map),
                issued_at=normalize_date(row.get(COLUMNS["issued_at"]) or ""),
                valid_to=normalize_date(row.get(COLUMNS["valid_to"]) or "")
                or ((row.get(COLUMNS["valid_to"]) or "").strip() or None),
                authority=FSTEC_AUTHORITY,
                source=source,
            )
            index.setdefault(inn, []).append(record)
        self._index = index
        self._source = source
        try:
            published = datetime.fromisoformat(str(source.published_at))
            age_h = (datetime.now(UTC) - published).total_seconds() / 3600
        except (TypeError, ValueError):
            age_h = 0.0
        return PreparedSource(
            source=source,
            stale=age_h > ctx.max_age_h,
            records_indexed=sum(len(items) for items in index.values()),
            path=path.as_posix(),
        )

    def lookup(self, inn: str) -> list[RegistryRecord]:
        return list(self._index.get(inn, []))

    @property
    def status_of_source(self) -> Status:
        return "unknown"
