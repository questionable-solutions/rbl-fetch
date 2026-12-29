"""Persistent artifact adapters for local files and S3-compatible services."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlparse

from rbl_fetch.config.models import S3Cfg, StorageCfg


@dataclass(frozen=True)
class DocumentInfo:
    location: str
    modified_at: float


class DocumentStore(Protocol):
    def locate(self, relative_path: str) -> str: ...

    def exists(self, location: str) -> bool: ...

    def read(self, location: str) -> bytes: ...

    def write(self, location: str, payload: bytes) -> None: ...

    def move(self, source: str, destination: str) -> None: ...

    def delete(self, location: str) -> None: ...

    def list(self, prefix: str = "") -> list[DocumentInfo]: ...


class FileSystemStore:
    def __init__(self, output_root: Path) -> None:
        self.output_root = output_root

    def _path(self, location: str) -> Path:
        path = Path(location)
        return path if path.is_absolute() else self.output_root / path

    def locate(self, relative_path: str) -> str:
        return (self.output_root / Path(relative_path)).as_posix()

    def exists(self, location: str) -> bool:
        return self._path(location).is_file()

    def read(self, location: str) -> bytes:
        return self._path(location).read_bytes()

    def write(self, location: str, payload: bytes) -> None:
        target = self._path(location)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with part.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(part, target)

    def move(self, source: str, destination: str) -> None:
        target = self._path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(self._path(source)), str(target))

    def delete(self, location: str) -> None:
        self._path(location).unlink()

    def list(self, prefix: str = "") -> list[DocumentInfo]:
        root = self._path(prefix)
        if not root.is_dir():
            return []
        return [
            DocumentInfo(location=path.as_posix(), modified_at=path.stat().st_mtime)
            for path in root.rglob("*")
            if path.is_file() and not path.name.endswith(".part")
        ]


class S3Store:
    def __init__(self, cfg: S3Cfg, *, client: Any = None) -> None:
        self.cfg = cfg
        self.prefix = cfg.prefix.strip("/")
        if client is None:
            try:
                import boto3
            except ImportError as exc:
                raise RuntimeError("S3 support requires the 'rbl-fetch[s3]' extra") from exc
            credentials: dict[str, str] = {}
            if cfg.access_key_id is not None and cfg.secret_access_key is not None:
                credentials = {
                    "aws_access_key_id": cfg.access_key_id,
                    "aws_secret_access_key": cfg.secret_access_key,
                }
            client = boto3.client(
                "s3",
                endpoint_url=cfg.endpoint_url,
                region_name=cfg.region_name,
                **credentials,
            )
        self.client = client

    def locate(self, relative_path: str) -> str:
        key = self._key(relative_path)
        return f"s3://{self.cfg.bucket}/{key}"

    def _key(self, relative_path: str) -> str:
        relative = relative_path.lstrip("/")
        return f"{self.prefix}/{relative}" if self.prefix else relative

    def _parts(self, location: str) -> tuple[str, str]:
        parsed = urlparse(location)
        if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.lstrip("/"):
            raise ValueError(f"invalid S3 document URI: {location!r}")
        return parsed.netloc, parsed.path.lstrip("/")

    def exists(self, location: str) -> bool:
        from botocore.exceptions import ClientError

        bucket, key = self._parts(location)
        try:
            self.client.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return False
            raise
        return True

    def read(self, location: str) -> bytes:
        bucket, key = self._parts(location)
        response = self.client.get_object(Bucket=bucket, Key=key)
        return cast(bytes, response["Body"].read())

    def write(self, location: str, payload: bytes) -> None:
        bucket, key = self._parts(location)
        self.client.put_object(Bucket=bucket, Key=key, Body=payload)

    def move(self, source: str, destination: str) -> None:
        source_bucket, source_key = self._parts(source)
        destination_bucket, destination_key = self._parts(destination)
        self.client.copy_object(
            Bucket=destination_bucket,
            Key=destination_key,
            CopySource={"Bucket": source_bucket, "Key": source_key},
        )
        self.client.delete_object(Bucket=source_bucket, Key=source_key)

    def delete(self, location: str) -> None:
        bucket, key = self._parts(location)
        self.client.delete_object(Bucket=bucket, Key=key)

    def list(self, prefix: str = "") -> list[DocumentInfo]:
        paginator = self.client.get_paginator("list_objects_v2")
        documents: list[DocumentInfo] = []
        for page in paginator.paginate(Bucket=self.cfg.bucket, Prefix=self._key(prefix)):
            for item in page.get("Contents", []):
                documents.append(
                    DocumentInfo(
                        location=f"s3://{self.cfg.bucket}/{item['Key']}",
                        modified_at=item["LastModified"].timestamp(),
                    )
                )
        return documents


def build_document_store(cfg: StorageCfg) -> DocumentStore:
    if cfg.kind == "s3":
        assert cfg.s3 is not None
        return S3Store(cfg.s3)
    assert cfg.output_root is not None
    return FileSystemStore(cfg.output_root)
