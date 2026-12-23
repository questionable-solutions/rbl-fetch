"""Rостранснадзор registry cards addressed by an explicit ``rdId``."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Literal

import httpx

from rbl_fetch.registries.base import (
    ExtractDocument,
    ExtractRequest,
    PreparedSource,
    RegistryContext,
    RegistryRecord,
    RegistrySchemaMismatch,
    RegistrySource,
    RegistryUnavailable,
)
from rbl_fetch.registries.file_csv import normalize_date, normalize_status

DEFAULT_URL = "https://rostransnadzor.gov.ru/deyatelnost/razresitelnye-dokumenty"


class _WireDataParser(HTMLParser):
    payload: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "wire:initial-data" and value:
                self.payload = value


def _text(record: dict[str, Any], key: str) -> str:
    value = record.get(key)
    return "" if value is None else str(value).strip()


def _date(record: dict[str, Any], key: str) -> str | None:
    value = _text(record, key)
    return normalize_date(value) or normalize_date(value[:10])


def _nested_names(record: dict[str, Any], key: str, field: str) -> list[str]:
    value = record.get(key) or []
    if not isinstance(value, list):
        return []
    return [_text(item, field) for item in value if isinstance(item, dict) and _text(item, field)]


def parse_card(payload: bytes, *, status_map: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Parse Livewire's initial data and return the normalized card record."""
    parser = _WireDataParser()
    parser.feed(payload.decode("utf-8"))
    if not parser.payload:
        raise RegistrySchemaMismatch("wire:initial-data is missing")
    try:
        initial = json.loads(parser.payload)
        record = initial["serverMemo"]["data"]["docsList"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RegistrySchemaMismatch("serverMemo.data.docsList[0] is missing") from exc
    if not isinstance(record, dict):
        raise RegistrySchemaMismatch("docsList[0] must be an object")

    status_caption = _text(record, "foreignDocstatusCaption")
    activity = _text(record, "ActivityName")
    inn = _text(record, "SubjectInn")
    erul = _text(record, "ErulNumber")
    number = _text(record, "RDNumber")
    version = _text(record, "rdVersion")
    missing = [
        name
        for name, value in (
            ("SubjectInn", inn),
            ("ActivityName", activity),
            ("foreignDocstatusCaption", status_caption),
            ("rdVersion", version),
        )
        if not value
    ]
    if not erul and not number:
        missing.append("ErulNumber/RDNumber")
    if missing:
        raise RegistrySchemaMismatch(f"card lacks required fields: {', '.join(missing)}")
    return {
        "inn": inn,
        "ogrn": _text(record, "SubjectOgrn") or None,
        "rd_id": _text(record, "rdId"),
        "erul": erul or None,
        "series": _text(record, "RDSeries") or None,
        "number": number or None,
        "activity": activity,
        "works": _nested_names(record, "WorkTypes", "WorkTypeName"),
        "addresses": _nested_names(record, "ActivityAddresses", "ActivityAddressName"),
        "authority": _text(record, "IssuedByName"),
        "issued_at": _date(record, "IssuedDate"),
        "valid_to": normalize_date(_text(record, "Expiring")) or _text(record, "Expiring") or None,
        "status_caption": status_caption,
        "status": normalize_status(status_caption, status_map),
        "registry_version": f"{version}.{_text(record, 'rdSubversion') or '0'}",
        "published_at": _text(record, "UpdatedAt") or _text(record, "publishedAt") or None,
    }


class RostransLookupAdapter:
    adapter_id = "rostrans_lookup"
    mode: Literal["snapshot", "lookup", "file"] = "lookup"

    def __init__(
        self,
        url: str | None = None,
        *,
        status_map: dict[str, list[str]] | None = None,
        dataset_id: str | None = None,
    ) -> None:
        self.url = (url or DEFAULT_URL).rstrip("/")
        self.status_map = status_map
        self.dataset_id = dataset_id or "rostrans-lic"

    def prepare(self, ctx: RegistryContext) -> PreparedSource:
        raise RegistryUnavailable("rostrans_lookup requires rd_id-based registry extracts")

    def lookup(self, inn: str) -> list[RegistryRecord]:
        return []

    def extract(self, req: ExtractRequest) -> ExtractDocument:
        if not req.rd_id:
            raise RegistryUnavailable("rd_id_missing")
        url = f"{self.url}?rdId={req.rd_id}"
        try:
            with httpx.Client(
                timeout=req.timeout_s,
                follow_redirects=True,
                headers={"User-Agent": req.user_agent, "Referer": self.url},
            ) as client:
                response = client.get(url)
        except httpx.HTTPError as exc:
            raise RegistryUnavailable(f"Rostrans card request failed: {exc}") from exc
        if response.status_code >= 400:
            raise RegistryUnavailable(f"Rostrans card returned HTTP {response.status_code}")
        payload = response.content
        card = parse_card(payload, status_map=self.status_map)
        card["rd_id"] = str(card["rd_id"] or req.rd_id)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        source = RegistrySource(
            dataset_id=self.dataset_id,
            url=url,
            published_at=card["published_at"],
            fetched_at=now,
            sha256=hashlib.sha256(payload).hexdigest(),
            bytes=len(payload),
        )
        return ExtractDocument(
            document_form="card", payload=payload, payload_kind="html", source=source, **card
        )
