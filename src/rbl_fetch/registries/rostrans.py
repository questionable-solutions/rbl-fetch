"""Ространснадзор licence record card: the only source of the licence status (Приложение E).

The register does not expose ``rdId`` in its search results, so the card is opened exactly as a
human does: ``GET /deyatelnost/razresitelnye-dokumenty?rdId=<rdId>``. The whole record lives in the
``wire:initial-data`` attribute (Livewire JSON); no captcha, no session, but the WAF rejects a bare
curl, hence the browser ``User-Agent`` and ``Referer`` from the config.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from html import unescape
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

ROSTRANS_CARD_URL = (
    "https://rostransnadzor.gov.ru/deyatelnost/razresitelnye-dokumenty?rdId={rd_id}"
)
ROSTRANS_REFERER = "https://rostransnadzor.gov.ru/"
WIRE_ATTR = "wire:initial-data"
# Fields that must be present in docsList[0] for the record to be usable (Приложение E.4).
REQUIRED_FIELDS = ("SubjectInn", "ActivityName", "foreignDocstatusCaption", "rdId")
VERSION_FIELDS = ("rdVersion", "rdSubversion")


class _WireParser(HTMLParser):
    """Collect the Livewire state attribute from a server-rendered page."""

    def __init__(self) -> None:
        super().__init__()
        self.wire: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.wire is not None:
            return
        for name, value in attrs:
            if name == WIRE_ATTR and value:
                self.wire = value


def _wire_json(html: bytes) -> dict[str, Any]:
    parser = _WireParser()
    parser.feed(html.decode("utf-8", errors="replace"))
    if parser.wire is None:
        raise RegistrySchemaMismatch(
            f"карточка без атрибута {WIRE_ATTR}: вёрстка источника изменилась"
        )
    try:
        payload = json.loads(unescape(parser.wire))
    except json.JSONDecodeError as exc:
        raise RegistrySchemaMismatch(f"{WIRE_ATTR} не разбирается как JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise RegistrySchemaMismatch(f"{WIRE_ATTR} не является объектом")
    return payload


def _record_of(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        docs = payload["serverMemo"]["data"]["docsList"]
    except (KeyError, TypeError) as exc:
        raise RegistrySchemaMismatch("карточка без serverMemo.data.docsList") from exc
    if not isinstance(docs, list) or not docs or not isinstance(docs[0], dict):
        raise RegistrySchemaMismatch("в карточке нет записи docsList[0]")
    record: dict[str, Any] = docs[0]
    missing = [name for name in REQUIRED_FIELDS if not str(record.get(name) or "").strip()]
    if not str(record.get("ErulNumber") or "").strip() and not str(
        record.get("RDNumber") or ""
    ).strip():
        missing.append("ErulNumber|RDNumber")
    if missing:
        raise RegistrySchemaMismatch(f"карточка без обязательных полей: {missing}")
    return record


def _text(record: dict[str, Any], name: str) -> str | None:
    value = record.get(name)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _version(record: dict[str, Any]) -> str | None:
    version = _text(record, "rdVersion")
    subversion = _text(record, "rdSubversion")
    if not version:
        return None
    if "." in version or subversion is None:
        return version
    return f"{version}.{subversion}"


def _values(record: dict[str, Any], name: str, key: str) -> list[str]:
    raw = record.get(name)
    if not isinstance(raw, list):
        return []
    values: list[str] = []
    for item in raw:
        text = str(item.get(key) or "").strip() if isinstance(item, dict) else str(item).strip()
        if text:
            values.append(text)
    return values


class RostransLookupAdapter:
    adapter_id = "rostrans_lookup"
    mode: Literal["snapshot", "lookup", "file"] = "lookup"
    # The register has no bulk export with a status column and its search returns no rdId
    # (Приложение E.3), so this adapter serves extracts, not reconciliation.
    reconcile_supported = False

    def __init__(
        self,
        url: str = ROSTRANS_CARD_URL,
        dataset_id: str | None = None,
        *,
        status_map: dict[str, list[str]] | None = None,
        user_agent: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url
        self.dataset_id = dataset_id
        self.status_map = status_map
        self.user_agent = user_agent
        self.timeout_s = timeout_s
        self._transport = transport

    def prepare(self, ctx: RegistryContext) -> PreparedSource:
        raise RegistryUnavailable(
            "rostrans_lookup не умеет сверку: у ведомства нет выгрузки со статусом; "
            "для сверки используйте file_csv (spec.md §4.3.6)"
        )

    def lookup(self, inn: str) -> list[RegistryRecord]:
        return []

    # -- extract ---------------------------------------------------------
    def extract(self, request: ExtractRequest) -> ExtractDocument:
        if not request.rd_id:
            raise RegistryUnavailable("rd_id_missing")
        url = self.url.format(rd_id=request.rd_id)
        headers = {
            "User-Agent": self.user_agent,
            "Referer": ROSTRANS_REFERER,
            "Accept-Language": "ru-RU,ru;q=0.9",
        }
        try:
            with httpx.Client(
                follow_redirects=True, timeout=self.timeout_s, transport=self._transport
            ) as client:
                response = client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise RegistryUnavailable(f"карточка {request.rd_id}: {exc}") from exc
        if response.status_code != 200:
            raise RegistryUnavailable(
                f"карточка {request.rd_id}: HTTP {response.status_code}"
            )
        payload = response.content
        record = _record_of(_wire_json(payload))
        fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
        source = RegistrySource(
            dataset_id=self.dataset_id,
            url=url,
            published_at=None,
            fetched_at=fetched_at,
            sha256=hashlib.sha256(payload).hexdigest(),
            bytes=len(payload),
        )
        caption = _text(record, "foreignDocstatusCaption") or ""
        valid_to_raw = _text(record, "Expiring")
        valid_to = normalize_date(valid_to_raw or "")
        if valid_to is None and valid_to_raw:
            valid_to = "бессрочно" if "бессроч" in valid_to_raw.lower() else valid_to_raw
        return ExtractDocument(
            document_form="card",
            rd_id=_text(record, "rdId") or request.rd_id,
            erul=_text(record, "ErulNumber"),
            number=_text(record, "RDNumber"),
            series=_text(record, "RDSeries"),
            activity=_text(record, "ActivityName") or "",
            works=_values(record, "WorkTypes", "WorkTypeName"),
            addresses=_values(record, "ActivityAddresses", "ActivityAddressName"),
            authority=_text(record, "IssuedByName") or "",
            license_date=normalize_date(_text(record, "IssuedDate") or ""),
            valid_to=valid_to,
            status_caption=caption,
            status=normalize_status(caption, self.status_map),
            registry_version=_version(record),
            published_at=None,
            payload=payload,
            payload_kind="html",
            source=source,
            company_inn=_text(record, "SubjectInn"),
            company_ogrn=_text(record, "SubjectOgrn"),
            company_name=_text(record, "SubjectName"),
        )
