"""S3 document operations use checked boto3 requests without network access."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

import rbl_fetch.storage as storage_module
from rbl_fetch.config.models import S3Cfg, StorageCfg
from rbl_fetch.documents import S3Store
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


def test_storage_keeps_pointer_local_and_archives_s3_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    stub = Stubber(client)
    store = _store(client)
    cfg = StorageCfg(kind="s3", s3=S3Cfg(bucket="licenses", prefix="rbl"))
    monkeypatch.setattr(storage_module, "build_document_store", lambda output_dir, config: store)
    storage = Storage(tmp_path, cfg)
    directory = tmp_path / "company-a"
    first_location = "s3://licenses/rbl/company-a/a.pdf"
    second_location = "s3://licenses/rbl/company-a/b.pdf"
    first_payload = b"%PDF-1.7 first"
    second_payload = b"%PDF-1.7 second"
    stub.add_response("list_objects_v2", {}, {"Bucket": "licenses", "Prefix": "rbl/company-a"})
    stub.add_response(
        "put_object",
        {},
        {"Bucket": "licenses", "Key": "rbl/company-a/a.pdf", "Body": first_payload},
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

    with stub:
        storage.store(
            directory, first_payload, _ref(first_location, first_payload), None, "a", changed=True
        )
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
    pointer_path = tmp_path / "company-a" / "current.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    assert pointer["extract"]["path"] == second_location
    assert not (tmp_path / "company-a" / "b.pdf").exists()
