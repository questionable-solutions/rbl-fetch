"""EGRUL extract parsing (spec.md §5.2, Приложение B).

Real extracts are a two-column table: numbered field names on the left (x < 300),
values on the right. Rows are top-aligned, so a value belongs to the closest field
row at or above it; multi-line values simply continue downward. Page footers and the
bare record ordinal (``1``, ``2``, …) are filtered out.

``parse_pdf`` works on coordinates; ``parse_extract`` keeps the simpler text-stream
parser for layouts without coordinates (tests, older extracts).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import Any

from pdfminer.high_level import extract_pages, extract_text
from pdfminer.layout import LAParams, LTTextLine

from rbl_fetch.matching import normalize

SECTION_HEADER = "сведения о лицензиях"
NEXT_SECTION = re.compile(r"^сведения (?:о|об)\s", re.IGNORECASE)
DATE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")
NUMBERED_LABEL = re.compile(r"^(\d{1,3})[.)\s]+(\D.*)$")
FOOTER = re.compile(
    r"^(выписка из егрюл|огрн \d+|инн \d+$|кпп \d+$"
    r"|страница \d+ из|\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}$)",
    re.IGNORECASE,
)
ORDINAL = re.compile(r"^\d{1,3}$")
VALUE_COLUMN_X = 300.0
LABEL_CONTINUATION_X = 85.0

LABELS: dict[str, tuple[str, ...]] = {
    "number": ("серия и номер лицензии",),
    "issued_at": ("дата лицензии", "дата предоставления лицензии"),
    "valid_from": ("дата начала действия лицензии",),
    "valid_to": ("дата окончания действия лицензии", "срок действия лицензии"),
    "activity": ("наименование лицензируемого вида деятельности",),
    "authority": ("наименование лицензирующего органа",),
    "order": ("номер и дата приказа",),
}
DATE_FIELDS = {"issued_at", "valid_from", "valid_to"}


class ExtractParseError(Exception):
    """The section exists but a record could not be parsed."""


@dataclass(frozen=True)
class ParsedLicence:
    number: str
    issued_at: str | None
    valid_from: str | None
    valid_to: str | None
    activity: str
    authority: str
    order: str | None
    raw: str


@dataclass(frozen=True)
class ParsedExtract:
    text: str
    licences: tuple[ParsedLicence, ...]
    has_section: bool


@dataclass(frozen=True)
class _Line:
    page: int
    y0: float
    y1: float
    x0: float
    text: str

    @property
    def key(self) -> float:
        return self.page * 10_000 + (1_000 - self.y0)


@dataclass
class _Field:
    name: str
    key: float
    page: int
    values: list[str]


def pdf_to_text(data: bytes) -> str:
    return extract_text(
        io.BytesIO(data),
        laparams=LAParams(line_margin=0.3, char_margin=2.0, word_margin=0.1),
    )


def _iso(value: str) -> str | None:
    match = DATE.match(value.strip())
    if match:
        day, month, year = match.groups()
        return f"{year}-{month}-{day}"
    return None


def _looks_date(value: str) -> bool:
    return _iso(value) is not None or normalize(value) == "бессрочно"


def _clean(lines: list[str]) -> list[str]:
    return [line.strip() for line in lines if not (line.strip() and FOOTER.match(line.strip()))]


def _section_lines(text: str) -> list[str] | None:
    lines = _clean(text.splitlines())
    start = None
    for index, line in enumerate(lines):
        if SECTION_HEADER in normalize(line):
            start = index + 1
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start, len(lines)):
        if lines[index] and NEXT_SECTION.match(lines[index]):
            end = index
            break
    return lines[start:end]


def _field_of_label(text: str) -> str | None:
    normalized = normalize(text)
    for field, variants in LABELS.items():
        if any(normalized.startswith(variant) for variant in variants):
            return field
    return None


def _next_non_blank(lines: list[str], start: int) -> str | None:
    for index in range(start, len(lines)):
        if lines[index]:
            return lines[index]
    return None


def _record_from(values: dict[str, str], raw: list[str]) -> ParsedLicence:
    number = values.get("number", "").strip()
    activity = values.get("activity", "").strip()
    authority = values.get("authority", "").strip()
    if not number or not activity:
        raise ExtractParseError(f"licence record without number/activity: {raw[:3]!r}")
    if not authority:
        raise ExtractParseError(f"licence record without authority: {number!r}")
    valid_to = values.get("valid_to", "").strip() or None
    return ParsedLicence(
        number=number,
        issued_at=_iso(values.get("issued_at", "")),
        valid_from=_iso(values.get("valid_from", "")),
        valid_to=_iso(valid_to or "") or valid_to,
        activity=activity,
        authority=authority,
        order=values.get("order"),
        raw="\n".join(raw).strip(),
    )


# --------------------------------------------------------------- text layout


def _tokens(lines: list[str]) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    buffer: list[str] = []
    for index, line in enumerate(lines):
        if not line:
            if buffer:
                tokens.append(("value", " ".join(buffer)))
                buffer = []
            continue
        numbered = NUMBERED_LABEL.match(line)
        if numbered:
            if buffer:
                tokens.append(("value", " ".join(buffer)))
                buffer = []
            tokens.append(("label#", numbered.group(2).strip()))
            continue
        if _field_of_label(line) is not None:
            if buffer:
                tokens.append(("value", " ".join(buffer)))
                buffer = []
            tokens.append(("label", line))
            continue
        if (
            tokens
            and not buffer
            and tokens[-1][0] == "label#"
            and line[:1].islower()
            and not _looks_date(line)
        ):
            tokens[-1] = ("label#", f"{tokens[-1][1]} {line}")
            continue
        if ORDINAL.match(line) and not buffer:
            upcoming = _next_non_blank(lines, index + 1)
            if upcoming is not None and NUMBERED_LABEL.match(upcoming):
                tokens.append(("boundary", line))
                continue
        buffer.append(line)
    if buffer:
        tokens.append(("value", " ".join(buffer)))
    return tokens


def _parse_tokens(tokens: list[tuple[str, str]]) -> list[ParsedLicence]:
    licences: list[ParsedLicence] = []
    current: dict[str, str] = {}
    raw: list[str] = []
    pending: list[str | None] = []
    last_field: str | None = None

    def finish() -> None:
        nonlocal current, raw, pending, last_field
        if current.get("number"):
            licences.append(_record_from(current, raw))
        current, raw, pending, last_field = {}, [], [], None

    for kind, text in tokens:
        if kind == "boundary":
            finish()
            continue
        if kind.startswith("label"):
            field = _field_of_label(text)
            if field == "number" and current.get("number"):
                finish()
            pending.append(field)
            raw.append(text)
            continue
        raw.append(text)
        if not pending:
            continue
        field = pending[0]
        if field is None:
            pending.pop(0)
            continue
        if field in DATE_FIELDS and not _looks_date(text):
            if last_field in ("activity", "authority") and last_field in current:
                current[last_field] = f"{current[last_field]} {text}"
                continue
            pending.pop(0)
            continue
        current[field] = text
        pending.pop(0)
        last_field = field
    finish()
    return licences


def parse_extract(text: str) -> ParsedExtract:
    """Parse the licence section from plain text (layout without coordinates)."""
    lines = _section_lines(text)
    if lines is None:
        return ParsedExtract(text=text, licences=(), has_section=False)
    return ParsedExtract(text=text, licences=tuple(_parse_tokens(_tokens(lines))), has_section=True)


# ------------------------------------------------------------- pdf layout


def _layout_lines(data: bytes) -> list[_Line]:
    lines: list[_Line] = []
    for page_no, page in enumerate(extract_pages(io.BytesIO(data), laparams=None)):
        stack: list[Any] = [page]
        while stack:
            element = stack.pop()
            if isinstance(element, LTTextLine):
                text = element.get_text().strip()
                if text and not FOOTER.match(text):
                    lines.append(_Line(page_no, element.y0, element.y1, element.x0, text))
            elif hasattr(element, "__iter__"):
                stack.extend(list(element))
    lines.sort(key=lambda line: (line.page, -line.y0, line.x0))
    return lines


def _section_slice(lines: list[_Line]) -> list[_Line] | None:
    start = None
    for index, line in enumerate(lines):
        if normalize(line.text) == SECTION_HEADER:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if NEXT_SECTION.match(lines[index].text):
            end = index
            break
    return lines[start + 1 : end]


def _column_split(section: list[_Line]) -> float:
    """Values start well to the right of the label column (labels may wrap, values not)."""
    label_x = [line.x0 for line in section if NUMBERED_LABEL.match(line.text)]
    if not label_x:
        return VALUE_COLUMN_X
    return min(label_x) + 120.0


def _fields(section: list[_Line]) -> tuple[list[_Field], list[float]]:
    fields: list[_Field] = []
    ordinals: list[float] = []
    split = _column_split(section)
    left = [line for line in section if line.x0 < split]
    for line in left:
        numbered = NUMBERED_LABEL.match(line.text)
        if numbered:
            fields.append(_Field(numbered.group(2).strip(), line.key, line.page, []))
        elif ORDINAL.match(line.text):
            ordinals.append(line.key)  # record counter, may sit in the label column
        elif fields:
            fields[-1].name = f"{fields[-1].name} {line.text}"
    right = sorted(
        (line for line in section if line.x0 >= split),
        key=lambda line: line.key,
    )
    for line in right:
        if ORDINAL.match(line.text) and not any(abs(line.key - item.key) < 2 for item in left):
            ordinals.append(line.key)
            continue
        owner = next((field for field in reversed(fields) if field.key <= line.key + 0.5), None)
        if owner is not None:
            owner.values.append(line.text)
    return fields, ordinals


def _values(field: _Field) -> str:
    return " ".join(field.values).strip()


def _build_records(fields: list[_Field], ordinals: list[float]) -> list[ParsedLicence]:
    licences: list[ParsedLicence] = []
    current: dict[str, str] = {}
    raw: list[str] = []

    def finish() -> None:
        nonlocal current, raw
        if current.get("number"):
            licences.append(_record_from(current, raw))
        current, raw = {}, []

    previous_key = float("-inf")
    for field in sorted(fields, key=lambda item: item.key):
        if any(previous_key <= ordinal < field.key for ordinal in ordinals):
            finish()
        previous_key = field.key
        name = _field_of_label(field.name)
        raw.append(field.name)
        if name is None:
            continue
        if name == "number" and current.get("number"):
            finish()
        value = _values(field)
        raw.append(value)
        if name in DATE_FIELDS and not _looks_date(value):
            continue
        current[name] = value
    finish()
    return licences


def parse_pdf(data: bytes) -> ParsedExtract:
    """Parse the licence section of a real extract using text coordinates."""
    text = pdf_to_text(data)
    section = _section_slice(_layout_lines(data))
    if section is None:
        return ParsedExtract(text=text, licences=(), has_section=False)
    fields, ordinals = _fields(section)
    if not fields:
        # Layout without a numbered table (value right under its label): text walk.
        return parse_extract(text)
    licences = _build_records(fields, ordinals)
    if not licences:
        raise ExtractParseError("licence section found but no record could be built")
    return ParsedExtract(text=text, licences=tuple(licences), has_section=True)
