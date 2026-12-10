"""State diff (spec.md §7.2) and reconcile verdicts (spec.md §8.2.1)."""

from __future__ import annotations

from datetime import date, timedelta

from rbl_fetch.reconcile import _verdict
from rbl_fetch.registries.base import RegistryRecord, RegistrySource
from rbl_fetch.state import CompanyState, LicenceRecord, StoredLicence, diff

SOURCE = RegistrySource(
    dataset_id="fstec-reg1",
    url="https://reestr.fstec.ru/",
    published_at="2026-12-07T17:39:00+03:00",
    fetched_at="2026-12-09T01:00:00+10:00",
    sha256="0" * 64,
    bytes=100,
)


def record(number: str = "Л050-00101-25/00012345") -> LicenceRecord:
    return LicenceRecord(
        license_type="fstec.tzki",
        department="fstec",
        number=number,
        issued_at="2026-12-08",
        valid_to="бессрочно",
        activity="Техническая защита конфиденциальной информации",
        authority="ФСТЭК России",
    )


def stored(number: str = "Л050-00101-25/00012345", status: str = "active") -> StoredLicence:
    return StoredLicence(
        license_type="fstec.tzki",
        department="fstec",
        fingerprint=record(number).fingerprint,
        number=number,
        issued_at="2026-12-08",
        valid_to="бессрочно",
        activity="Техническая защита конфиденциальной информации",
        authority="ФСТЭК России",
        first_seen="2026-12-09T01:00:00+10:00",
        last_seen="2026-12-09T01:00:00+10:00",
        status=status,
    )


def registry_record(
    number: str = "Л050-00101-25/00012345",
    status: str = "active",
    issued: str | None = "2026-12-08",
) -> RegistryRecord:
    return RegistryRecord(
        inn="2540000000",
        ogrn=None,
        number=number,
        registry_number=number,
        activity=["Техническая защита конфиденциальной информации"],
        status=status,  # type: ignore[arg-type]
        issued_at=issued,
        valid_to=None,
        authority="ФСТЭК России",
        source=SOURCE,
    )


def test_diff_detects_appeared_changed_and_gone() -> None:
    changes, _ = diff(None, [record()], run_id="r1", now="t1")
    assert [item.change for item in changes] == ["appeared"]

    state = CompanyState(company_id="company-a", inn="2540000000", licences=[stored()])
    changes, _ = diff(state, [record()], run_id="r2", now="t2")
    assert [item.change for item in changes] == ["unchanged"]

    changes, updated = diff(state, [record("Л050-00202-25/00099999")], run_id="r3", now="t3")
    assert [item.change for item in changes] == ["changed"]
    assert updated[0].fingerprint != stored().fingerprint

    changes, updated = diff(state, [], run_id="r4", now="t4")
    assert [item.change for item in changes] == ["disappeared"]
    assert updated[0].status == "gone"


def test_verdicts() -> None:
    assert _verdict([], None, grace_days=10)[0] == "match"
    assert _verdict([], stored(), grace_days=10)[0] == "egrul_only"
    assert _verdict([registry_record()], stored(), grace_days=10)[0] == "match"
    assert (
        _verdict([registry_record(number="Л050-99999")], stored(), grace_days=10)[0]
        == "number_mismatch"
    )
    fresh = (date.today() - timedelta(days=3)).isoformat()
    old = (date.today() - timedelta(days=60)).isoformat()
    assert _verdict([registry_record(issued=old)], None, grace_days=10)[0] == "registry_only"
    assert _verdict([registry_record(issued=fresh)], None, grace_days=10)[0] == "egrul_lagging"
    assert _verdict([registry_record(issued=old)], None, grace_days=10)[0] == "registry_only"

    terminated = registry_record(status="terminated")
    assert _verdict([terminated], stored(), grace_days=10)[0] == "terminated_in_registry"
    assert _verdict([terminated], None, grace_days=10)[0] == "match"
