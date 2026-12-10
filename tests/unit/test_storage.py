"""Storage modes: one current extract plus archive (spec.md §7.1)."""

from __future__ import annotations

import json
from pathlib import Path

from rbl_fetch.config.models import QualifiedType, StorageCfg
from rbl_fetch.storage import ExtractRef, Storage, sha256_bytes


def qtype(type_id: str = "tzki") -> QualifiedType:
    return QualifiedType.model_validate(
        {
            "department": "fstec",
            "type_id": type_id,
            "license_type": f"fstec.{type_id}",
            "title": "ТЗКИ",
            "department_title": "ФСТЭК России",
            "required": True,
            "authority_any": ["ФСТЭК"],
            "activity_all": ["техническая защита"],
            "activity_any": [],
            "activity_none": [],
            "lag_grace_days": 10,
        }
    )


def ref_for(directory: Path, name: str, payload: bytes, date: str, number: str) -> ExtractRef:
    path = directory / name
    return ExtractRef(
        path=path.as_posix(),
        sha256=sha256_bytes(payload),
        bytes=len(payload),
        pages=10,
        number=number,
        date=date,
    )


def make_storage(tmp_path: Path, keep: str = "current") -> Storage:
    cfg = StorageCfg.model_validate(
        {"layout": "{company_id}/{department}/{license_type}/{year}", "keep": keep}
    )
    return Storage(tmp_path, cfg)


def test_first_store_creates_current_pointer(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    payload = b"%PDF-1.7 first"
    ref = ref_for(tmp_path / "company-a/fstec/tzki/2026", "a.pdf", payload, "2026-12-09", "N1")

    stored, previous = storage.store(directory, payload, ref, licence, "company-a", changed=True)

    assert stored is True
    assert previous is None
    pointer = json.loads((directory / "current.json").read_text(encoding="utf-8"))
    assert pointer["extract"]["number"] == "N1"
    assert (directory / "a.pdf").is_file()


def test_same_bytes_are_not_stored_twice(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    payload = b"%PDF-1.7 same"
    ref = ref_for(tmp_path / "company-a/fstec/tzki/2026", "a.pdf", payload, "2026-12-09", "N1")
    storage.store(directory, payload, ref, licence, "company-a", changed=True)

    again = ref_for(tmp_path / "company-a/fstec/tzki/2026", "b.pdf", payload, "2026-12-10", "N1")
    stored, previous = storage.store(directory, payload, again, licence, "company-a", changed=True)

    assert (stored, previous) == (False, None)


def test_unchanged_run_keeps_the_existing_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    first = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "a.pdf", b"%PDF-1.7 one", "2026-12-09", "N1"
    )
    storage.store(directory, b"%PDF-1.7 one", first, licence, "company-a", changed=True)

    second = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "b.pdf", b"%PDF-1.7 two", "2026-12-10", "N2"
    )
    stored, _ = storage.store(
        directory, b"%PDF-1.7 two", second, licence, "company-a", changed=False
    )

    assert stored is False
    assert not (directory / "b.pdf").exists()


def test_change_archives_previous_version(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    first = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "a.pdf", b"%PDF-1.7 one", "2026-12-09", "N1"
    )
    storage.store(directory, b"%PDF-1.7 one", first, licence, "company-a", changed=True)

    second = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "b.pdf", b"%PDF-1.7 two", "2026-12-10", "N2"
    )
    stored, previous = storage.store(
        directory, b"%PDF-1.7 two", second, licence, "company-a", changed=True
    )

    assert stored is True
    assert previous is not None and previous.endswith("archive/a.pdf")
    assert (directory / "archive" / "a.pdf").is_file()
    assert (directory / "b.pdf").is_file()
    assert not (directory / "a.pdf").exists()


def test_same_file_name_change_keeps_old_bytes_in_archive(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    name = "2540000000_EGRUL_2026-12-09_N1.pdf"
    first = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", name, b"%PDF-1.7 old", "2026-12-09", "N1"
    )
    storage.store(directory, b"%PDF-1.7 old", first, licence, "company-a", changed=True)

    second = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", name, b"%PDF-1.7 new", "2026-12-09", "N1"
    )
    stored, previous = storage.store(
        directory, b"%PDF-1.7 new", second, licence, "company-a", changed=True
    )

    assert stored is True
    assert previous == "company-a/fstec/tzki/2026/archive/" + name
    assert (directory / name).read_bytes() == b"%PDF-1.7 new"
    assert (directory / "archive" / name).read_bytes() == b"%PDF-1.7 old"
    current = storage.current(directory)
    assert current is not None and current.sha256 == sha256_bytes(b"%PDF-1.7 new")


def test_keep_all_writes_every_extract(tmp_path: Path) -> None:
    storage = make_storage(tmp_path, keep="all")
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    first = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "a.pdf", b"%PDF-1.7 one", "2026-12-09", "N1"
    )
    storage.store(directory, b"%PDF-1.7 one", first, licence, "company-a", changed=False)
    second = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", "b.pdf", b"%PDF-1.7 two", "2026-12-10", "N2"
    )
    stored, _ = storage.store(
        directory, b"%PDF-1.7 two", second, licence, "company-a", changed=False
    )

    assert stored is True
    assert (directory / "a.pdf").is_file() and (directory / "b.pdf").is_file()


def test_broken_pointer_is_recovered_from_the_newest_pdf(tmp_path: Path) -> None:
    storage = make_storage(tmp_path)
    licence = qtype()
    directory = storage.directory("company-a", "2540000000", licence, 2026)
    name = "2540000000_EGRUL_2026-12-09_N1.pdf"
    first = ref_for(
        tmp_path / "company-a/fstec/tzki/2026", name, b"%PDF-1.7 one", "2026-12-09", "N1"
    )
    storage.store(directory, b"%PDF-1.7 one", first, licence, "company-a", changed=True)
    (directory / "current.json").unlink()

    recovered = storage.current(directory)

    assert recovered is not None
    assert recovered.path.endswith(name)
    assert recovered.date == "2026-12-09"
