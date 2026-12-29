"""МЧС registry lookup and public HTML license cards."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from html.parser import HTMLParser
from typing import Any, Literal

import httpx

from rbl_fetch.matching import normalize, normalize_number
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

DEFAULT_URL = "https://digital.mchs.gov.ru/fgpn/license"
RD_ID = re.compile(r"^\d{2}-\d{2}-\d{4}-\d{6}$")
ERUL = re.compile(r"^Л\d{3}-\d{5}-\d{2}/\d+$")
CARD_LINK = re.compile(r"/fgpn/license/(\d{2}-\d{2}-\d{4}-\d{6})(?:$|[?#])")


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _CardsParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.cards: list[dict[str, Any]] = []
        self._card: dict[str, Any] | None = None
        self._card_depth = 0
        self._in_paragraph = False
        self._in_label = False
        self._label_parts: list[str] = []
        self._value_parts: list[str] = []
        self._in_address = False
        self._address_parts: list[str] = []
        self._in_work = False
        self._work_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "div":
            if self._card is None and "card" in classes:
                self._card = {"works": [], "addresses": []}
                self._card_depth = 1
            elif self._card is not None:
                self._card_depth += 1
        if self._card is None:
            return
        if tag == "a":
            href = attributes.get("href") or ""
            match = CARD_LINK.search(href)
            if match:
                self._card["rd_id"] = match.group(1)
        for key in ("id", "data-target"):
            value = (attributes.get(key) or "").removeprefix("#")
            if value.startswith("history-modal-"):
                rd_id = value.removeprefix("history-modal-")
                if RD_ID.match(rd_id):
                    self._card["rd_id"] = rd_id
        if tag == "p":
            self._in_paragraph = True
            self._label_parts = []
            self._value_parts = []
        elif tag == "span" and self._in_paragraph and not self._label_parts:
            self._in_label = True
        elif tag == "li" and "address" in classes:
            self._in_address = True
            self._address_parts = []
        elif tag == "li" and self._in_address:
            self._in_work = True
            self._work_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "span":
            self._in_label = False
        elif tag == "p" and self._in_paragraph:
            self._assign(_clean(self._label_parts), _clean(self._value_parts))
            self._in_paragraph = False
            self._in_label = False
        elif tag == "li" and self._card is not None:
            if self._in_work:
                work = _clean(self._work_parts)
                if work:
                    self._card["works"].append(work)
                self._in_work = False
            elif self._in_address:
                address = _clean(self._address_parts)
                if address:
                    self._card["addresses"].append(address)
                self._in_address = False
        elif tag == "div" and self._card is not None:
            self._card_depth -= 1
            if self._card_depth == 0:
                self.cards.append(self._card)
                self._card = None

    def handle_data(self, data: str) -> None:
        if self._card is None:
            return
        if self._in_work:
            self._work_parts.append(data)
        elif self._in_address:
            self._address_parts.append(data)
        if self._in_paragraph:
            if self._in_label:
                self._label_parts.append(data)
            else:
                self._value_parts.append(data)

    def _assign(self, label: str, value: str) -> None:
        if self._card is None or not value:
            return
        fields = {
            "огрн": "ogrn",
            "инн": "inn",
            "номер лицензии": "number",
            "статус реестровой записи": "status_caption",
            "лицензируемый вид деятельности (в составе работ)": "activity",
            "дата предоставления лицензии (формирования реестровой записи)": "issued_at",
            "срок действия лицензии": "valid_to",
            "наименование лицензирующего органа": "authority",
        }
        field = fields.get(normalize(label).rstrip(":"))
        if field is not None:
            self._card[field] = value


def parse_cards(
    payload: bytes, *, status_map: dict[str, list[str]] | None = None
) -> list[dict[str, Any]]:
    parser = _CardsParser()
    parser.feed(payload.decode("utf-8"))
    cards: list[dict[str, Any]] = []
    for card in parser.cards:
        missing = [
            field
            for field in ("inn", "number", "activity", "status_caption", "authority", "rd_id")
            if not card.get(field)
        ]
        if missing:
            raise RegistrySchemaMismatch(f"МЧС card lacks required fields: {', '.join(missing)}")
        number = str(card["number"])
        issued_at = normalize_date(str(card.get("issued_at") or ""))
        if card.get("issued_at") and issued_at is None:
            raise RegistrySchemaMismatch("МЧС card has an invalid issued_at")
        valid_to = str(card.get("valid_to") or "").strip()
        cards.append(
            {
                **card,
                "erul": number if ERUL.match(number) else None,
                "issued_at": issued_at,
                "valid_to": normalize_date(valid_to) or valid_to or None,
                "status": normalize_status(str(card["status_caption"]), status_map),
            }
        )
    return cards


class MchsLookupAdapter:
    adapter_id = "mchs_lookup"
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
        self.dataset_id = dataset_id or "mchs-lic"
        self._index: dict[str, list[RegistryRecord]] = {}

    def _client(self, user_agent: str, timeout_s: float) -> httpx.Client:
        return httpx.Client(
            timeout=timeout_s,
            follow_redirects=True,
            headers={
                "User-Agent": user_agent,
                "Referer": self.url,
                "Accept-Language": "ru-RU,ru;q=0.9",
            },
        )

    @staticmethod
    def _get(client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        try:
            response = client.get(url, **kwargs)
        except httpx.HTTPError as exc:
            raise RegistryUnavailable(f"МЧС request failed: {exc}") from exc
        if response.status_code >= 400:
            raise RegistryUnavailable(f"МЧС returned HTTP {response.status_code}")
        return response

    def _source(self, response: httpx.Response) -> RegistrySource:
        return RegistrySource(
            dataset_id=self.dataset_id,
            url=str(response.url),
            published_at=None,
            fetched_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            sha256=hashlib.sha256(response.content).hexdigest(),
            bytes=len(response.content),
        )

    def _record(self, card: dict[str, Any], source: RegistrySource) -> RegistryRecord:
        return RegistryRecord(
            inn=str(card["inn"]),
            ogrn=card.get("ogrn"),
            number=card["number"],
            registry_number=card.get("erul") or card["number"],
            activity=[card["activity"], *card["works"]],
            status=card["status"],
            issued_at=card.get("issued_at"),
            valid_to=card.get("valid_to"),
            authority=card["authority"],
            source=source,
        )

    def prepare(self, ctx: RegistryContext) -> PreparedSource:
        if ctx.offline:
            raise RegistryUnavailable("offline: МЧС lookup requires network or a stored card")
        index: dict[str, list[RegistryRecord]] = {}
        digest = hashlib.sha256()
        total_bytes = 0
        fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._client(ctx.user_agent, ctx.timeout_s) as client:
            for inn in sorted(ctx.inn_scope):
                response = self._get(client, self.url, params={"search": inn})
                source = self._source(response)
                cards = [
                    card
                    for card in parse_cards(response.content, status_map=self.status_map)
                    if card["inn"] == inn
                ]
                for card in cards:
                    index.setdefault(inn, []).append(self._record(card, source))
                digest.update(inn.encode("ascii"))
                digest.update(response.content)
                total_bytes += len(response.content)
                if total_bytes > ctx.max_bytes:
                    raise RegistryUnavailable(f"МЧС responses exceed max_bytes={ctx.max_bytes}")
        self._index = index
        source = RegistrySource(
            dataset_id=self.dataset_id,
            url=self.url,
            published_at=None,
            fetched_at=fetched_at,
            sha256=digest.hexdigest(),
            bytes=total_bytes,
        )
        return PreparedSource(
            source=source,
            stale=False,
            records_indexed=sum(len(records) for records in index.values()),
            path="",
        )

    def lookup(self, inn: str) -> list[RegistryRecord]:
        return list(self._index.get(inn, []))

    def extract(self, req: ExtractRequest) -> ExtractDocument:
        if req.rd_id is not None and not RD_ID.match(req.rd_id):
            raise RegistryUnavailable("rd_id_invalid")
        with self._client(req.user_agent, req.timeout_s) as client:
            if req.rd_id:
                rd_id = req.rd_id
            else:
                response = self._get(client, self.url, params={"search": req.inn})
                candidates = [
                    card
                    for card in parse_cards(response.content, status_map=self.status_map)
                    if card["inn"] == req.inn
                ]
                if req.expected_erul:
                    candidates = [
                        card
                        for card in candidates
                        if normalize_number(card.get("erul")) == normalize_number(req.expected_erul)
                    ]
                if req.expected_number and len(candidates) > 1:
                    candidates = [
                        card
                        for card in candidates
                        if normalize_number(card.get("number"))
                        == normalize_number(req.expected_number)
                    ]
                if not candidates:
                    raise RegistryUnavailable("extract_not_found")
                if len(candidates) > 1:
                    raise RegistryUnavailable("extract_ambiguous: specify rd_id")
                rd_id = str(candidates[0]["rd_id"])
            response = self._get(client, f"{self.url}/{rd_id}")
        cards = parse_cards(response.content, status_map=self.status_map)
        if not cards:
            raise RegistrySchemaMismatch("МЧС response contains no license card")
        card = next((item for item in cards if item["rd_id"] == rd_id), cards[0])
        source = self._source(response)
        return ExtractDocument(
            document_form="card",
            inn=card["inn"],
            ogrn=card.get("ogrn"),
            rd_id=rd_id,
            erul=card.get("erul"),
            series=None,
            number=card["number"],
            activity=card["activity"],
            works=card["works"],
            addresses=card["addresses"],
            authority=card["authority"],
            issued_at=card.get("issued_at"),
            valid_to=card.get("valid_to"),
            status_caption=card["status_caption"],
            status=card["status"],
            registry_version=None,
            published_at=None,
            payload=response.content,
            payload_kind="html",
            source=source,
        )
