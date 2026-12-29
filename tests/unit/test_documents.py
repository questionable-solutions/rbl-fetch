from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import PurePosixPath
from unittest.mock import Mock, patch

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from rbl_fetch.config.models import S3Cfg, StorageCfg
from rbl_fetch.documents import S3Store
from rbl_fetch.registries.base import RegistryContext
from rbl_fetch.registries.fstec import COLUMNS, FstecSnapshotAdapter
from rbl_fetch.state import CompanyState, load_state, save_state
from rbl_fetch.storage import ExtractRef, Storage, sha256_bytes


def _store(client: object) -> S3Store:
    return S3Store(S3Cfg(bucket="licenses", prefix="rbl"), client=client)


def _client() -> object:
    return boto3.client(
        "s3",
        region_name="ru-central1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def _ref(location: str, payload: bytes) -> ExtractRef:
    return ExtractRef(
        path=location,
        sha256=sha256_bytes(payload),
        bytes=len(payload),
        pages=None,
        number="N1",
        date="2026-12-23",
    )


def test_s3_uses_explicit_credentials() -> None:
    with patch("boto3.client", return_value=Mock()) as create_client:
        store = S3Store(
            S3Cfg(
                bucket="licenses",
                endpoint_url="https://storage.example.local",
                region_name="ru-central1",
                access_key_id="test-access-key",
                secret_access_key="test-secret-key",
            )
        )

    assert store.client is create_client.return_value
    create_client.assert_called_once_with(
        "s3",
        endpoint_url="https://storage.example.local",
        region_name="ru-central1",
        aws_access_key_id="test-access-key",
        aws_secret_access_key="test-secret-key",
    )


def test_s3_credentials_must_be_set_together() -> None:
    with pytest.raises(ValueError, match="must be set together"):
        S3Cfg(bucket="licenses", access_key_id="test-access-key")


def test_s3_document_operations() -> None:
    client = _client()
    stub = Stubber(client)
    store = _store(client)
    source = "s3://licenses/rbl/company-a/a.pdf"
    destination = "s3://licenses/rbl/company-a/archive/a.pdf"
    payload = b"%PDF-1.7 test"
    stub.add_response(
        "put_object", {}, {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf", "Body": payload}
    )
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(payload), len(payload))},
        {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"},
    )
    stub.add_response(
        "head_object",
        {"ContentLength": len(payload)},
        {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"},
    )
    stub.add_response(
        "copy_object",
        {"CopyObjectResult": {"ETag": '"test"'}},
        {
            "Bucket": "licenses",
            "Key": "rbl/company-a/archive/a.pdf",
            "CopySource": {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"},
        },
    )
    stub.add_response("delete_object", {}, {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"})
    stub.add_response(
        "list_objects_v2",
        {
            "Contents": [
                {
                    "Key": "rbl/company-a/archive/a.pdf",
                    "LastModified": datetime(2026, 12, 23, tzinfo=UTC),
                }
            ]
        },
        {"Bucket": "licenses", "Prefix": "rbl/"},
    )
    stub.add_response(
        "delete_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/archive/a.pdf"},
    )

    with stub:
        store.write(source, payload)
        assert store.read(source) == payload
        assert store.exists(source) is True
        store.move(source, destination)
        documents = store.list()
        assert [item.location for item in documents] == [destination]
        assert documents[0].modified_at == datetime(2026, 12, 23, tzinfo=UTC).timestamp()
        store.delete(destination)


def test_s3_missing_document_returns_false() -> None:
    client = _client()
    stub = Stubber(client)
    store = _store(client)
    stub.add_client_error(
        "head_object",
        service_error_code="404",
        http_status_code=404,
        expected_params={"Bucket": "licenses", "Key": "rbl/missing.pdf"},
    )

    with stub:
        assert store.exists("s3://licenses/rbl/missing.pdf") is False


def test_storage_keeps_pointer_in_s3_and_archives_s3_document() -> None:
    client = _client()
    stub = Stubber(client)
    store = _store(client)
    cfg = StorageCfg(kind="s3", s3=S3Cfg(bucket="licenses", prefix="rbl"))
    storage = Storage(cfg, document_store=store)
    directory = PurePosixPath("company-a")
    pointer_location = "s3://licenses/rbl/company-a/current.json"
    first_location = "s3://licenses/rbl/company-a/a.pdf"
    second_location = "s3://licenses/rbl/company-a/b.pdf"
    first_payload = b"%PDF-1.7 first"
    second_payload = b"%PDF-1.7 second"
    first_ref = _ref(first_location, first_payload)
    first_pointer = json.dumps({"extract": first_ref.as_event(stored=True, previous=None)}).encode()

    stub.add_client_error(
        "head_object",
        service_error_code="404",
        http_status_code=404,
        expected_params={"Bucket": "licenses", "Key": "rbl/company-a/current.json"},
    )
    stub.add_response("list_objects_v2", {}, {"Bucket": "licenses", "Prefix": "rbl/company-a"})
    stub.add_response(
        "put_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf", "Body": first_payload},
    )
    stub.add_response(
        "put_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/current.json", "Body": ANY},
    )
    stub.add_response(
        "head_object",
        {"ContentLength": len(first_pointer)},
        {"Bucket": "licenses", "Key": "rbl/company-a/current.json"},
    )
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(first_pointer), len(first_pointer))},
        {"Bucket": "licenses", "Key": "rbl/company-a/current.json"},
    )
    for _ in range(2):
        stub.add_response(
            "head_object",
            {"ContentLength": len(first_payload)},
            {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"},
        )
    stub.add_client_error(
        "head_object",
        service_error_code="404",
        http_status_code=404,
        expected_params={"Bucket": "licenses", "Key": "rbl/company-a/archive/a.pdf"},
    )
    stub.add_response(
        "copy_object",
        {"CopyObjectResult": {"ETag": '"test"'}},
        {
            "Bucket": "licenses",
            "Key": "rbl/company-a/archive/a.pdf",
            "CopySource": {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"},
        },
    )
    stub.add_response("delete_object", {}, {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf"})
    stub.add_response(
        "put_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/b.pdf", "Body": second_payload},
    )
    stub.add_response(
        "put_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/current.json", "Body": ANY},
    )

    with stub:
        storage.store(directory, first_payload, first_ref, None, "a", changed=True)
        stored, previous = storage.store(
            directory,
            second_payload,
            _ref(second_location, second_payload),
            None,
            "a",
            changed=True,
        )

    assert stored is True
    assert previous == "s3://licenses/rbl/company-a/archive/a.pdf"
    assert pointer_location == storage.document_path(directory / "current.json")


def test_s3_state_is_available_to_a_new_storage_instance() -> None:
    client = _client()
    stub = Stubber(client)
    cfg = StorageCfg(kind="s3", s3=S3Cfg(bucket="licenses", prefix="rbl"))
    company_state = CompanyState(company_id="company-a", inn="2540000000")
    payload = json.dumps(company_state.as_json(), ensure_ascii=False, indent=2).encode("utf-8")
    key = "rbl/_state/company-a.json"
    location = f"s3://licenses/{key}"
    stub.add_response("put_object", {}, {"Bucket": "licenses", "Key": key, "Body": payload})
    stub.add_response(
        "head_object", {"ContentLength": len(payload)}, {"Bucket": "licenses", "Key": key}
    )
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(payload), len(payload))},
        {"Bucket": "licenses", "Key": key},
    )

    first_storage = Storage(cfg, document_store=_store(client))
    second_storage = Storage(cfg, document_store=_store(client))
    with stub:
        save_state(first_storage, company_state)
        loaded = load_state(second_storage, "company-a")

    assert loaded is not None
    assert loaded.company_id == "company-a"
    assert loaded.last_extract is None
    assert second_storage.document_store.locate("_state/company-a.json") == location


def test_offline_fstec_snapshot_is_read_from_s3_in_a_new_context() -> None:
    client = _client()
    stub = Stubber(client)
    cfg = StorageCfg(kind="s3", s3=S3Cfg(bucket="licenses", prefix="rbl"))
    storage = Storage(cfg, document_store=_store(client))
    pointer_key = "rbl/_registries/fstec/fstec-reg1/latest.json"
    snapshot_key = "rbl/_registries/fstec/fstec-reg1/2026-12-24/fstec-reg1.csv"
    snapshot_location = f"s3://licenses/{snapshot_key}"
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    latest = {
        "dataset_id": "fstec-reg1",
        "url": "https://example.test/fstec.csv",
        "sha256": "abc",
        "bytes": 100,
        "fetched_at": now,
        "published_at": now,
        "path": "_registries/fstec/fstec-reg1/2026-12-24/fstec-reg1.csv",
    }
    pointer_payload = json.dumps(latest).encode()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS.values())
    writer.writerow(
        [
            "Л-1",
            "01.01.2026",
            "31.12.2026",
            "1022500000000",
            "2540000000",
            "техническая защита",
            "действует",
        ]
    )
    csv_payload = buffer.getvalue().encode()
    stub.add_response(
        "head_object",
        {"ContentLength": len(pointer_payload)},
        {"Bucket": "licenses", "Key": pointer_key},
    )
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(pointer_payload), len(pointer_payload))},
        {"Bucket": "licenses", "Key": pointer_key},
    )
    stub.add_response(
        "head_object",
        {"ContentLength": len(csv_payload)},
        {"Bucket": "licenses", "Key": snapshot_key},
    )
    stub.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(csv_payload), len(csv_payload))},
        {"Bucket": "licenses", "Key": snapshot_key},
    )
    ctx = RegistryContext(
        inn_scope=frozenset({"2540000000"}),
        store=storage.document_store,
        offline=True,
        refresh=False,
        max_bytes=2_000_000,
        timeout_s=30,
        user_agent="rbl-fetch tests",
        refresh_h=24,
        max_age_h=48,
    )

    with stub:
        prepared = FstecSnapshotAdapter("https://example.test/fstec.csv", None).prepare(ctx)

    assert prepared.path == snapshot_location
    assert prepared.records_indexed == 1
