"""Filtered runs must not destroy state of the types they do not look at."""

from __future__ import annotations

from rbl_fetch.state import CompanyState, LicenceRecord, StoredLicence, diff


def record(license_type: str) -> LicenceRecord:
    return LicenceRecord(
        license_type=license_type,
        department=license_type.split(".")[0],
        number="N-1",
        issued_at="2026-12-08",
        valid_to="бессрочно",
        activity="Техническая защита",
        authority="ФСТЭК России",
    )


def stored(license_type: str) -> StoredLicence:
    return StoredLicence(
        license_type=license_type,
        department=license_type.split(".")[0],
        fingerprint=record(license_type).fingerprint,
        number="N-1",
        issued_at="2026-12-08",
        valid_to="бессрочно",
        activity="Техническая защита",
        authority="ФСТЭК России",
        first_seen="t1",
        last_seen="t1",
    )


def test_out_of_scope_types_are_preserved() -> None:
    state = CompanyState(
        company_id="company-a",
        inn="2540000000",
        licences=[stored("fstec.tzki"), stored("fstec.szki")],
    )
    changes, updated = diff(
        state, [record("fstec.tzki")], run_id="r2", now="t2", scope={"fstec.tzki"}
    )

    assert [item.change for item in changes] == ["unchanged"]
    assert {item.license_type: item.status for item in updated} == {
        "fstec.tzki": "active",
        "fstec.szki": "active",
    }


def test_in_scope_absent_type_is_gone() -> None:
    state = CompanyState(company_id="company-a", inn="2540000000", licences=[stored("fstec.tzki")])
    changes, updated = diff(state, [], run_id="r2", now="t2", scope={"fstec.tzki"})

    assert [item.change for item in changes] == ["disappeared"]
    assert updated[0].status == "gone"
