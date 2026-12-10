"""Storage slots: one EGRUL extract per company, registry artefacts per type (§7.1, §7.6)."""

from __future__ import annotations

import json
import os
import time
from datetime import date
from pathlib import Path

from rbl_fetch.config.models import QualifiedType, StorageCfg
from rbl_fetch.storage import ExtractRef, Storage, sha256_bytes

TODAY = date(2026, 12, 10)


def qtype(type_id: str = "prr_port", department: str = "rostrans") -> QualifiedType:
    return QualifiedType.model_validate(
        {
            "department": department,
            "type_id": type_id,
            "license_type": f"{department}.{type_id}",
            "title": "ПРР",
            "department_title": "Ространснадзор",
            "required": False,
            "authority_any": ["Ространснадзор"],
            "activity_all": ["погрузочно-разгрузочная"],
            "activity_any": [],
            "activity_none": [],
            "lag_grace_days": 10,
        }
    )


def make_storage(tmp_path: Path, keep: str = "current") -> Storage:
    cfg = StorageCfg.model_validate(
        {
            "egrul_layout": "{company_id}",
            "layout": "{company_id}/{department}/{license_type}/{year}",
            "keep": keep,
        }
    )
    return Storage(tmp_path, cfg)


def egrul_ref(
    storage: Storage, name: str, payload: bytes, *, when: str = "2026-12-10", number: str = "N1"
) -> ExtractRef:
    path = storage.output_dir / "company-a" / name
    return ExtractRef(
        path=storage.relative(path),
        sha256=sha256_bytes(payload),
        bytes=len(payload),
        pages=10,
        number=number,
        date=when,
    )


def store_egrul(
    storage: Storage, payload: bytes, *, changed: bool, name: str = "a.pdf"
) -> tuple[bool, str | None, bool]:
    ref = egrul_ref(storage, f"2540000000_EGRUL_2026-12-10_{name}", payload)
    return storage.store_egrul(
        "company-a", "2540000000", payload, ref, changed=changed, today=TODAY
    )


def test_egrul_extract_lives_once_in_the_company_root(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    payload = b"%PDF-1.7 first"

    stored, previous, recovered = store_egrul(storage, payload, changed=True)

    assert (stored, previous, recovered) == (True, None, False)
    root = tmp_path / "company-a"
    assert (root / "2540000000_EGRUL_2026-12-10_a.pdf").read_bytes() == payload
    pointer = json.loads((root / "current.json").read_text(encoding="utf-8"))
    assert pointer["kind"] == "egrul"
    assert pointer["schema_version"] == 2
    assert pointer["company_id"] == "company-a"
    assert not (root / "archive").exists()
    # No per-type copies of the EGRUL document (spec.md §7.1).
    assert not any(path.is_dir() for path in root.iterdir())


def test_same_bytes_are_not_stored_twice(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    payload = b"%PDF-1.7 same"
    store_egrul(storage, payload, changed=True)

    stored, previous, _ = store_egrul(storage, payload, changed=True, name="b.pdf")

    assert (stored, previous) == (False, None)
    assert not (tmp_path / "company-a/2540000000_EGRUL_2026-12-10_b.pdf").exists()


def test_unchanged_run_keeps_the_existing_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    store_egrul(storage, b"%PDF-1.7 one", changed=True)

    stored, _, _ = store_egrul(storage, b"%PDF-1.7 two", changed=False, name="b.pdf")

    assert stored is False
    assert not (tmp_path / "company-a/2540000000_EGRUL_2026-12-10_b.pdf").exists()


def test_change_archives_previous_version(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    store_egrul(storage, b"%PDF-1.7 one", changed=True)

    stored, previous, _ = store_egrul(storage, b"%PDF-1.7 two", changed=True, name="b.pdf")

    assert stored is True
    assert previous == "company-a/archive/2540000000_EGRUL_2026-12-10_a.pdf"
    assert (tmp_path / "company-a/archive/2540000000_EGRUL_2026-12-10_a.pdf").is_file()
    assert not (tmp_path / "company-a/2540000000_EGRUL_2026-12-10_a.pdf").exists()


def test_same_file_name_change_keeps_old_bytes_in_archive(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    name = "2540000000_EGRUL_2026-12-10_NA.pdf"
    store_egrul(storage, b"%PDF-1.7 old", changed=True, name="NA.pdf")

    stored, previous, _ = store_egrul(storage, b"%PDF-1.7 new", changed=True, name="NA.pdf")

    assert stored is True
    assert previous == f"company-a/archive/{name}"
    assert (tmp_path / "company-a" / name).read_bytes() == b"%PDF-1.7 new"
    assert (tmp_path / "company-a/archive" / name).read_bytes() == b"%PDF-1.7 old"
    current, _ = storage.egrul_current(tmp_path / "company-a")
    assert current is not None and current.sha256 == sha256_bytes(b"%PDF-1.7 new")


def test_keep_all_writes_every_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path, keep="all")
    store_egrul(storage, b"%PDF-1.7 one", changed=False, name="a.pdf")
    stored, _, _ = store_egrul(storage, b"%PDF-1.7 two", changed=False, name="b.pdf")

    assert stored is True
    root = tmp_path / "company-a"
    assert (root / "2540000000_EGRUL_2026-12-10_a.pdf").is_file()
    assert (root / "2540000000_EGRUL_2026-12-10_b.pdf").is_file()


def test_broken_pointer_is_recovered_from_the_newest_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    store_egrul(storage, b"%PDF-1.7 one", changed=True, name="NA.pdf")
    directory = tmp_path / "company-a"
    (directory / "current.json").write_text("{}", encoding="utf-8")

    current, recovered = storage.egrul_current(directory)

    assert recovered is True
    assert current is not None
    assert current.path.endswith("2540000000_EGRUL_2026-12-10_NA.pdf")
    assert current.date == "2026-12-10"


def pointer(status: str = "active", version: str = "7.0") -> dict[str, object]:
    return {
        "company_id": "company-a",
        "department": "rostrans",
        "license_type": "rostrans.prr_port",
        "document_form": "card",
        "rd_id": "1100000000",
        "status": status,
        "registry_version": version,
        "fetched_at": "2026-12-10T09:12:00+10:00",
        "extract": {"path": "x", "sha256": "0" * 64, "bytes": 1},
        "artifacts": [],
    }


def registry_dir(storage: Storage) -> Path:
    return storage.directory("company-a", "2540000000", qtype(), 2026, today=TODAY)


def test_registry_artifact_is_written_once_and_archived_on_change(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    directory = registry_dir(storage)
    card = b'{"status": "active"}'
    html = b"<html>card</html>"
    files = [
        ("2540000000_rostrans_prr_port_2026-12-10.card.json", card),
        ("2540000000_rostrans_prr_port_2026-12-10.card.html", html),
    ]

    stored, previous = storage.store_registry(
        directory, files, pointer(), changed=True, primary=files[0][0]
    )

    assert (stored, previous) == (True, None)
    assert directory == tmp_path / "company-a/rostrans/prr_port/2026"
    written = json.loads((directory / "current.json").read_text(encoding="utf-8"))
    assert written["kind"] == "registry"
    assert written["license_type"] == "rostrans.prr_port"
    assert sorted(written["files"]) == sorted(name for name, _ in files)

    again, previous = storage.store_registry(
        directory, files, pointer(), changed=False, primary=files[0][0]
    )
    assert (again, previous) == (False, None)

    changed_files = [(files[0][0], b'{"status": "terminated"}'), files[1]]
    stored, previous = storage.store_registry(
        directory, changed_files, pointer(status="terminated"), changed=True, primary=files[0][0]
    )
    assert stored is True
    assert previous == f"company-a/rostrans/prr_port/2026/archive/{files[0][0]}"
    assert json.loads((directory / files[0][0]).read_text())["status"] == "terminated"
    assert (directory / "archive" / files[1][0]).is_file()


def test_registry_pointer_recovery(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    directory = registry_dir(storage)
    name = "2540000000_rostrans_prr_port_2026-12-10.card.json"
    storage.store_registry(
        directory,
        [(name, b'{"status": "active"}'), (name.replace(".json", ".html"), b"<html/>")],
        pointer(),
        changed=True,
        primary=name,
    )
    (directory / "current.json").unlink()

    recovered = storage.registry_current(directory)

    assert recovered is not None and recovered.recovered is True
    assert name in recovered.files
    assert recovered.document_form == "card"


def test_registry_recovery_ignores_legacy_egrul_copies(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    directory = registry_dir(storage)
    directory.mkdir(parents=True)
    (directory / "2540000000_EGRUL_2026-12-09_ЮЭ9965-26-274449277.pdf").write_bytes(b"%PDF")
    (directory / "current.json").write_text(
        '{"schema_version": 1, "extract": {"path": "x"}}', encoding="utf-8"
    )

    assert storage.registry_current(directory) is None


def test_retention_prunes_archive_but_never_the_current_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    store_egrul(storage, b"%PDF-1.7 one", changed=True, name="old.pdf")
    store_egrul(storage, b"%PDF-1.7 two", changed=True, name="new.pdf")
    archive = tmp_path / "company-a/archive/2540000000_EGRUL_2026-12-10_old.pdf"
    assert archive.is_file()
    stale = time.time() - 400 * 86_400
    os.utime(archive, (stale, stale))

    removed = storage.prune_archive(retention_days=30)

    assert removed == 1
    assert not archive.exists()
    assert (tmp_path / "company-a/2540000000_EGRUL_2026-12-10_new.pdf").is_file()
